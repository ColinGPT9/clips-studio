import { useEffect, useRef, useState } from 'react'
import { errorText } from '../../lib/api'
import { channelLink, clipto, type CliptoCampaign, type CliptoPicked } from '../../lib/clipto'
import { t } from '../../lib/i18n'
import type { Watch } from '../../lib/types'
import { platformLabel } from '../../lib/uploadpost'
import { useDialogFocus } from '../../lib/useDialogFocus'

/** "Add a campaign": sign up for one campaign by its name or its link. It is
 *  kept for its creator's channel, which is added first when it isn't watched
 *  yet. The lists are read because the person opened this window, also while
 *  every switch is off. */
export default function AddCampaign({
  watch,
  addChannel,
  onClose,
  onKept
}: {
  /** The channel it is for; without it, the campaign's own creator's. */
  watch?: Watch
  /** Adds a channel the way the page's own form does; its id. */
  addChannel?: (platform: 'youtube' | 'twitch' | 'kick', channel: string) => Promise<number>
  onClose: () => void
  onKept: (watchId: number) => void
}): JSX.Element {
  const box = useRef<HTMLDivElement>(null)
  const field = useRef<HTMLInputElement>(null)
  const [typed, setTyped] = useState('')
  const [found, setFound] = useState<CliptoCampaign[] | null>(null)
  const [more, setMore] = useState('')
  const [refused, setRefused] = useState<Record<string, string>>({})
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  // A campaign whose page names no channel: the person says whose it is.
  const [asking, setAsking] = useState<CliptoCampaign | null>(null)
  const [link, setLink] = useState('')
  useDialogFocus(box, onClose)
  useEffect(() => field.current?.focus(), [asking])

  useEffect(() => {
    let live = true
    const id = setTimeout(
      () => {
        clipto
          .campaigns(typed)
          .then((got) => {
            if (!live) return
            setFound(got.campaigns)
            setMore(got.more)
            setError(got.problem)
          })
          .catch((e) => live && setError(errorText(e)))
      },
      typed ? 250 : 0
    )
    return () => {
      live = false
      clearTimeout(id)
    }
  }, [typed])

  const addAndKeep = async (campaign: CliptoCampaign, channel: NonNullable<CliptoPicked['channel']>): Promise<void> => {
    const id = await addChannel!(channel.platform, channel.channel)
    try {
      await clipto.pick(campaign.address, id)
    } catch (e) {
      throw new Error(`${t(errorText(e))} ${t("The creator's channel is on your list now.")}`)
    }
    onKept(id)
  }

  const pick = async (campaign: CliptoCampaign): Promise<void> => {
    setBusy(campaign.uuid)
    setError('')
    try {
      const got = await clipto.pick(campaign.address, watch?.id)
      if (got.watch_id) onKept(got.watch_id)
      else if (got.channel) await addAndKeep(campaign, got.channel)
      else setAsking({ ...campaign, name: got.name || campaign.name })
    } catch (e) {
      setRefused((prev) => ({ ...prev, [campaign.uuid]: errorText(e) }))
    } finally {
      setBusy('')
    }
  }

  const answer = async (): Promise<void> => {
    const channel = channelLink(link)
    if (!asking || !channel) {
      setError('Paste a YouTube, Twitch or Kick channel link.')
      return
    }
    setBusy(asking.uuid)
    setError('')
    try {
      await addAndKeep(asking, channel)
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy('')
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 bg-base/80 backdrop-blur-sm grid place-items-center p-6"
      role="dialog"
      aria-modal="true"
      aria-label={t('Add a campaign')}
    >
      <div ref={box} tabIndex={-1} className="card w-full max-w-2xl space-y-3 max-h-[85vh] flex flex-col outline-none">
        <div className="flex items-start justify-between gap-4">
          <h3 className="font-semibold text-lg">
            {t('Add a campaign')}
            {watch && <span className="text-muted font-normal"> · {watch.name || watch.channel_key}</span>}
          </h3>
          <button className="btn-ghost !py-1 !px-3 text-sm" onClick={onClose}>
            {t('Close')}
          </button>
        </div>
        {asking ? (
          <div className="space-y-2">
            <p className="text-sm font-medium">{asking.name}</p>
            <label className="text-sm block space-y-1">
              <span>{t("Paste the creator's channel link.")}</span>
              <input
                className="input w-full"
                value={link}
                ref={field}
                placeholder="https://www.youtube.com/@channel"
                onChange={(e) => setLink(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void answer()
                }}
              />
            </label>
            <div className="flex gap-2">
              <button className="btn-accent" disabled={Boolean(busy) || !link.trim()} onClick={() => void answer()}>
                {busy ? t('Finding the channel…') : t('Add')}
              </button>
              <button className="btn-ghost" disabled={Boolean(busy)} onClick={() => setAsking(null)}>
                {t('Back')}
              </button>
            </div>
          </div>
        ) : (
          <>
            <input
              className="input w-full"
              value={typed}
              ref={field}
              placeholder={t("A creator, a campaign, or a campaign's link")}
              aria-label={t("A creator, a campaign, or a campaign's link")}
              onChange={(e) => setTyped(e.target.value)}
            />
            <div className="overflow-y-auto space-y-1 min-h-40" aria-busy={found === null}>
              {found === null && !error && <p className="text-sm text-muted">{t('Reading the list of campaigns…')}</p>}
              {found?.length === 0 && !error && (
                <p className="text-sm text-muted">
                  {t('No open campaign fits.')} {more && t(more)}
                </p>
              )}
              {found?.map((c) => {
                const reason = refused[c.uuid] || c.reason
                return (
                  <div
                    key={c.uuid || c.address}
                    className={`flex items-center gap-3 rounded-lg bg-raised/40 px-3 py-2 ${reason ? 'opacity-60' : ''}`}
                  >
                    <div className="min-w-0 flex-1">
                      <p className="text-sm font-medium truncate" title={c.name}>
                        {c.name || c.address}
                      </p>
                      <p className="text-xs text-muted">
                        {[...(c.site === 'vyro' ? ['Vyro'] : []), ...c.platforms.map(platformLabel), ...(c.pool === null ? [] : [t(c.pool ? 'Pool' : 'Pays per view')])].join(' · ')}
                      </p>
                      {reason && <p className="text-xs text-warn">{t(reason)}</p>}
                    </div>
                    <button
                      className="btn-ghost !px-2 !py-1 text-xs"
                      onClick={() => void window.studio?.openExternal(c.address)}
                    >
                      {t('Open')}
                    </button>
                    <button
                      className="btn-accent !px-2 !py-1 text-xs"
                      disabled={Boolean(busy) || Boolean(reason)}
                      onClick={() => void pick(c)}
                    >
                      {busy === c.uuid ? t('Reading…') : t('Add')}
                    </button>
                  </div>
                )
              })}
            </div>
          </>
        )}
        {error && <p className="text-sm text-error">{t(error)}</p>}
      </div>
    </div>
  )
}
