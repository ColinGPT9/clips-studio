import { useEffect, useState } from 'react'
import { api, errorText, type WoopSpace } from '../lib/api'
import { t } from '../lib/i18n'

/** Settings, WoopSocial: the app's own uploads there, and "Free up space".
 *
 *  Every clip posted through WoopSocial is first uploaded into its media
 *  library, and that copy stays after the post goes out. Free up space
 *  removes only those copies, of clips that are already posted. Posts still
 *  waiting are never touched, and nothing in Clips Kitty is: every clip stays
 *  here and can be posted again later.
 *
 *  WoopSocial reports neither the space used nor a total, so this counts only
 *  what Clips Kitty uploaded itself and shows no total of its own.
 */

function size(bytes: number): string {
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1)} GB`
  if (bytes >= 1e6) return `${Math.round(bytes / 1e6)} MB`
  return `${Math.max(1, Math.round(bytes / 1e3))} KB`
}

const nothingToFree = (): string =>
  `${t('Nothing to free right now. Free up space removes the copies of clips that are already posted.')} ${t(
    'Deleting old files in your WoopSocial media library also makes room.'
  )}`

export default function WoopSocialSpace(): JSX.Element | null {
  const [space, setSpace] = useState<WoopSpace | null>(null)
  const [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState<{ count: number; bytes: number } | null>(null)
  const [note, setNote] = useState('')

  const load = async (): Promise<void> => {
    try {
      setSpace(await api.woopSocialSpace())
    } catch {
      setSpace(null)
    }
  }

  useEffect(() => {
    void load()
  }, [])

  const check = async (): Promise<void> => {
    setBusy(true)
    setNote('')
    try {
      const dry = await api.woopSocialFreeSpace(true)
      if (dry.error) setNote(t(dry.error))
      else if (!dry.count) setNote(nothingToFree())
      else setConfirm({ count: dry.clips, bytes: dry.bytes })
    } catch (e) {
      setNote(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const free = async (): Promise<void> => {
    setBusy(true)
    setConfirm(null)
    try {
      const done = await api.woopSocialFreeSpace(false)
      setNote(
        done.count
          ? `${t('Freed space on WoopSocial:')} ${done.count} ${t(done.count === 1 ? 'copy' : 'copies')}. ${t('Your clips are still in Clips Kitty.')}`
          : nothingToFree()
      )
      await load()
    } catch (e) {
      setNote(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  if (!space) return null
  const about = space.bytes_unknown ? `${t('about')} ` : ''

  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between gap-3">
        <p className="text-xs text-muted">
          {space.copies
            ? `${t("Clips Kitty's uploads on WoopSocial:")} ${space.copies} ${t(space.copies === 1 ? 'copy' : 'copies')}, ${about}${size(space.bytes)}.`
            : t("Clips Kitty's uploads on WoopSocial: none yet.")}
        </p>
        <button
          className="btn-ghost !py-1 !px-3 text-xs shrink-0"
          disabled={busy}
          title={t(
            'Removes the WoopSocial copies of clips that are already posted. Posts still waiting are never touched. Your clips stay in Clips Kitty.'
          )}
          onClick={() => void check()}
        >
          {busy ? t('Checking…') : t('Free up space')}
        </button>
      </div>
      {confirm && (
        <div className="rounded-lg border border-raised p-2 space-y-1.5">
          <p className="text-xs text-ink">
            {`${t('Remove the WoopSocial copies of')} ${confirm.count} ${t(confirm.count === 1 ? 'posted clip' : 'posted clips')}${confirm.bytes ? ` (${t('about')} ${size(confirm.bytes)})` : ''}? ${t('Your clips stay in Clips Kitty, so you can post them again later.')}`}
          </p>
          <div className="flex gap-2">
            <button className="btn-accent !py-1 !px-3 text-xs" onClick={() => void free()}>
              {t('Remove copies')}
            </button>
            <button className="btn-ghost !py-1 !px-3 text-xs" onClick={() => setConfirm(null)}>
              {t('Cancel')}
            </button>
          </div>
        </div>
      )}
      {note && <p className="text-xs text-muted">{note}</p>}
      {space.recently_freed.length > 0 && (
        <details className="text-[11px] text-muted">
          <summary className="cursor-pointer">{t('Recently freed')}</summary>
          <ul className="mt-1 space-y-0.5">
            {space.recently_freed.map((f, i) => (
              <li key={`${f.clip_id}-${i}`} className="flex justify-between gap-2">
                <span className="truncate">{f.title || `${t('Clip')} ${f.clip_id}`}</span>
                <span className="shrink-0 tabular-nums">
                  {new Date(f.freed_at).toLocaleDateString()}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  )
}
