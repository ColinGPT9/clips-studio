import { useEffect, useId, useRef, useState } from 'react'
import { errorText } from '../../lib/api'
import { clipto, looking, needBrowser, BROWSER_NAME, type CliptoBrowser, type CliptoSiteId, type CliptoStatus, type CliptoView } from '../../lib/clipto'
import { t } from '../../lib/i18n'
import type { Watch } from '../../lib/types'
import { useDialogFocus } from '../../lib/useDialogFocus'

/** What happens to a video of a creator without an open campaign. */
export function WithoutCampaign({
  value,
  disabled = false,
  onChange
}: {
  value: CliptoView['without']
  disabled?: boolean
  onChange: (value: CliptoView['without']) => void
}): JSX.Element {
  // Several channels can show this at once; one shared name would untick the others.
  const group = useId()
  return (
    <fieldset className="space-y-1 text-sm" disabled={disabled}>
      <legend className="label">{t("When there's no campaign:")}</legend>
      {(
        [
          ['nothing', 'Do nothing', 'No download, no clips, no posts.'],
          ['normal', 'Post normally', "These posts count toward the same 5 a day, so they can take a campaign clip's place."]
        ] as const
      ).map(([id, label, hint]) => (
        <label key={id} className="flex items-center gap-2 cursor-pointer" title={t(hint)}>
          <input
            type="radio"
            name={group}
            className="size-4 accent-[#38BDF8]"
            checked={value === id}
            onChange={() => onChange(id)}
          />
          {t(label)}
        </label>
      ))}
    </fieldset>
  )
}

/** Which browser the campaign pages are opened in. */
export function BrowserChoice({
  status,
  disabled = false,
  onChange
}: {
  status: CliptoStatus
  disabled?: boolean
  onChange: (browser: CliptoBrowser) => void
}): JSX.Element {
  return (
    <label
      className="flex items-center gap-2 text-sm"
      title={t('Its own window, separate from yours. Changing it later means signing in once more.')}
    >
      <span className="label">{t('Browser:')}</span>
      {status.browsers.length > 1 ? (
        <select
          className="input !w-32"
          value={status.browser}
          disabled={disabled}
          onChange={(e) => onChange(e.target.value as CliptoBrowser)}
        >
          {status.browsers.map((b) => (
            <option key={b} value={b}>
              {BROWSER_NAME[b]}
            </option>
          ))}
        </select>
      ) : (
        <span>{status.browser ? BROWSER_NAME[status.browser] : t('none')}</span>
      )}
    </label>
  )
}

/** Signing in at the campaign sites, a row for each: one window, closed by
 *  the person. One site is enough. */
export function SignIn({
  status,
  disabled = false,
  onSignIn
}: {
  status: CliptoStatus
  disabled?: boolean
  onSignIn: (site: CliptoSiteId) => Promise<void>
}): JSX.Element {
  // Which row's window is open: the engine only says that one is.
  const [asked, setAsked] = useState<CliptoSiteId>('content_rewards')
  // Its first start takes up to a minute on a busy PC: said, so the press doesn't look lost.
  const [opening, setOpening] = useState(false)
  const open = async (site: CliptoSiteId): Promise<void> => {
    setAsked(site)
    setOpening(true)
    await onSignIn(site)
    setOpening(false)
  }
  // One half holds and the other doesn't: said, so a second round makes sense.
  const missing =
    status.signin.api === 'ok' && status.signin.site !== 'ok'
      ? t('Almost: sign in on contentrewards.com too.')
      : status.signin.site === 'ok' && status.signin.api !== 'ok'
        ? t('Almost: let Clips Kitty connect too.')
        : ''
  const hint: Record<CliptoSiteId, string> = {
    content_rewards: t(
      'Link your social accounts there too, so they know who to pay. Their sign-in also covers things Clips Kitty never uses.'
    ),
    vyro: t(
      "Link your social accounts there too, so they know who to pay. Vyro's rules forbid automation that collects or changes its data, so it could close your account."
    )
  }
  return (
    <div className="space-y-1">
      {status.sites.map((site) => {
        const said = site.id === 'content_rewards' && status.said
        const note = said || site.note ? t(said || site.note) : site.id === 'content_rewards' ? missing : ''
        return (
          <div key={site.id} className="flex items-center gap-2 flex-wrap text-sm" title={hint[site.id]}>
            <span className="label">{site.name}:</span>
            {status.window_open && asked === site.id ? (
              <span className="text-accent">
                {status.checking ? t('Checking your sign-in…') : t('Sign in in the window that opened, then close it.')}
              </span>
            ) : site.state === 'ok' ? (
              <span className="text-success">{t('Signed in')}</span>
            ) : opening && asked === site.id ? (
              <span className="text-accent">{t('Opening your browser. This can take a minute.')}</span>
            ) : (
              <>
                <button
                  className="btn-accent !px-2 !py-1 text-xs"
                  aria-label={`${site.name}: ${site.state === 'ended' ? t('Sign in again') : t('Sign in')}`}
                  disabled={disabled || opening || status.window_open}
                  onClick={() => void open(site.id)}
                >
                  {site.state === 'ended' ? t('Sign in again') : t('Sign in')}
                </button>
                {note && <span className="text-warn">{note}</span>}
              </>
            )}
          </div>
        )
      })}
    </div>
  )
}

/** "Turn on Clipto Mining": what it will do by itself, said once, and one OK.
 *  While it is open the desktop app looks for Chrome and Edge and can open
 *  the sign-in window (needBrowser). */
export default function CliptoBox({
  watch,
  watching,
  onClose,
  onOn
}: {
  watch: Watch
  /** "Watch channels" is on already. */
  watching: boolean
  onClose: () => void
  onOn: (view: CliptoView) => void
}): JSX.Element {
  const box = useRef<HTMLDivElement>(null)
  const [status, setStatus] = useState<CliptoStatus | null>(null)
  const [cannot, setCannot] = useState('')
  const [without, setWithout] = useState<CliptoView['without']>('nothing')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const live = useRef(true)
  // The browser is the same for every channel. One picked here stays in this
  // box until the person is signed in in it, or the channels that run would stop.
  const picked = useRef<CliptoStatus['browser']>('')
  useDialogFocus(box, onClose)

  // Beside everything else: Sign in can be pressed meanwhile, and the engine
  // opens its window right after this. A start that only took too long is no
  // problem of the PC's, and is tried again by "Sign in" and "Turn on".
  const check = async (): Promise<void> => {
    await clipto.tryBrowser(picked.current)
    const fresh = await clipto.status(0, picked.current)
    if (!live.current) return
    // Whether the person is signed in is only known by now, too; with the
    // sign-in window open, its own answers count.
    setStatus((seen) => {
      if (!seen || seen.browser !== fresh.browser) return seen
      return seen.window_open ? { ...seen, problem: fresh.problem } : fresh
    })
  }

  useEffect(() => {
    live.current = true
    const closed = needBrowser()
    void (async () => {
      try {
        const view = await clipto.view(watch.id)
        if (!live.current) return
        setCannot(view.cannot)
        setWithout(view.without)
        let seen = await clipto.status(5)
        while (live.current && looking(seen)) seen = await clipto.status(5)
        if (!live.current) return
        setStatus(seen)
        // Now, not at the first campaign: a PC that blocks this is noticed here.
        if (!seen.problem && !seen.window_open) await check()
      } catch (e) {
        if (live.current) setError(errorText(e))
      }
    })()
    return () => {
      live.current = false
      closed()
    }
  }, [watch.id])

  // The person is in the sign-in window, or a browser that was picked is still
  // looked at, which takes as long as the one before it needs to start: asked
  // until the sign-in is there.
  const waiting = status !== null && (status.window_open || !status.signed_in)
  useEffect(() => {
    if (!waiting) return
    const id = setInterval(() => {
      clipto
        .status(0, picked.current)
        .then((fresh) => {
          // Not an answer from before another browser was picked.
          if (live.current) setStatus((seen) => (seen?.browser === fresh.browser ? fresh : seen))
        })
        .catch(() => undefined)
    }, 1500)
    return () => clearInterval(id)
  }, [waiting])

  const act = async (fn: () => Promise<void>): Promise<void> => {
    setBusy(true)
    setError('')
    try {
      await fn()
    } catch (e) {
      if (live.current) setError(errorText(e))
    } finally {
      if (live.current) setBusy(false)
    }
  }

  const problem = cannot || status?.problem || ''
  const missing = !status
    ? t('Looking for your browser…')
    : problem
      ? t(problem)
      : !status.signed_in
        ? t('Sign in to Content Rewards or Vyro first.')
        : ''

  return (
    <div
      className="fixed inset-0 z-50 bg-base/80 backdrop-blur-sm grid place-items-center p-6"
      role="dialog"
      aria-modal="true"
      aria-label={t('Turn on Clipto Mining')}
    >
      <div ref={box} tabIndex={-1} className="card w-full max-w-lg space-y-4 max-h-[85vh] overflow-y-auto outline-none">
        <h3 className="font-semibold text-lg">
          {t('Turn on Clipto Mining')} <span className="text-muted font-normal">· {watch.name || watch.channel_key}</span>
        </h3>
        {problem && <p className="text-sm text-warn">{t(problem)}</p>}
        <WithoutCampaign value={without} disabled={busy} onChange={setWithout} />
        {status ? (
          status.browser && (
            <>
              <BrowserChoice
                status={status}
                disabled={busy || status.window_open}
                onChange={(b) =>
                  void act(async () => {
                    picked.current = b
                    setStatus(await clipto.status(0, b))
                    void check().catch(() => undefined)
                  })
                }
              />
              <div className="space-y-1 text-sm">
                <p>{t('Sign in to one or both:')}</p>
                <SignIn
                  status={status}
                  disabled={busy || Boolean(status.problem)}
                  onSignIn={(site) => act(async () => setStatus(await clipto.signIn(site, picked.current)))}
                />
                <p className="text-muted">{t('Link your YouTube, TikTok or Instagram there too, so they know who to pay.')}</p>
              </div>
            </>
          )
        ) : (
          <p className="text-sm text-muted">{t('Looking for your browser…')}</p>
        )}
        <div className="text-sm space-y-1">
          <p>{t('From now on Clips Kitty will, by itself:')}</p>
          <ul className="list-disc pl-5 space-y-0.5 text-muted">
            {!watching && (
              <li>{t("switch on 'Watch channels'. Other channels on this page that are set to On start too.")}</li>
            )}
            <li>{t('join campaigns and agree to their rules. Following them is up to you.')}</li>
            <li>{t('post campaign clips publicly')}</li>
            <li>{t('keep running when you close the window')}</li>
            <li>{t("delete a campaign video's download once its clips are posted. Your clips stay.")}</li>
          </ul>
          <p className="text-muted pt-1">
            {t('Your PC has to be on when posts go out. Clips Kitty keeps it awake while it watches channels.')}
          </p>
        </div>
        {error && <p className="text-sm text-error">{t(error)}</p>}
        <div className="flex justify-end gap-2">
          <button className="btn-ghost" onClick={onClose}>
            {t('Cancel')}
          </button>
          <span title={missing || undefined}>
            <button
              className="btn-accent"
              disabled={busy || Boolean(missing)}
              onClick={() =>
                void act(async () => {
                  const view = await clipto.set(watch.id, { on: true, without, agreed: true })
                  await window.studio?.tray?.set(true)
                  onOn(view)
                })
              }
            >
              {t('Turn on')}
            </button>
          </span>
        </div>
      </div>
    </div>
  )
}
