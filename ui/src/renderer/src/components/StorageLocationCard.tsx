// Settings > "Where Clips Kitty keeps its files" (#313): one folder for
// everything Clips Kitty makes and downloads, and a way to move it to
// another drive. The move itself runs in the main process with the engine
// stopped; StorageGate shows it full-window.
import { useEffect, useState } from 'react'
import { api, errorText, type StorageCheck, type StorageLocation } from '../lib/api'
import { t } from '../lib/i18n'
import { busyText, durationText, gb, localDay, refusalText, startMove, stopText } from '../lib/storageLocation'
import { Folder } from './icons'

const TOOLTIP =
  'Everything Clips Kitty makes and downloads is kept here: your clips, source videos, editor projects, AI models and your library. Pick another drive if C: is running out of space. Exported clips keep going to your export folder below. Files in a folder you pick stay on this PC even if you uninstall Clips Kitty.'

function fill(text: string, values: Record<string, string>): string {
  return text.replace(/\{(\w+)\}/g, (_m, k: string) => values[k] ?? '')
}

export default function StorageLocationCard(): JSX.Element | null {
  const [info, setInfo] = useState<StorageLocation | null>(null)
  const [answer, setAnswer] = useState<StorageCheck | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')

  const load = (): void => {
    api.storageLocation(true).then(setInfo).catch(() => setInfo(null))
  }
  useEffect(load, [])

  if (!info) {
    return (
      <div className="card space-y-2" aria-label={t('Where Clips Kitty keeps its files')}>
        <h3 className="font-semibold">{t('Where Clips Kitty keeps its files')}</h3>
        <p className="text-xs text-muted">{t('Checking…')}</p>
      </div>
    )
  }

  const canMove = info.available && !info.pinned && !!window.studio.storage
  const pinnedWhy =
    info.source === 'env'
      ? t('Set by the CLIPS_STUDIO_DATA_DIR setting')
      : info.source === 'settings'
        ? t('Set in settings.yaml (paths.data_dir)')
        : !info.available
          ? t('Moving the folder works in the installed app.')
          : ''
  const move = info.move

  const check = async (path: string): Promise<void> => {
    setBusy(true)
    setNote('')
    try {
      setAnswer(await api.storageCheck(path))
    } catch (e) {
      setNote(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const choose = async (): Promise<void> => {
    const picked = await window.studio.storage?.pickFolder('move')
    if (picked) await check(picked)
  }

  const go = async (target: string): Promise<void> => {
    setBusy(true)
    setNote('')
    try {
      // Checked before the engine is told to hold new work, so a move that
      // can't start now never leaves the queue or scheduled posts held.
      const can = await window.studio.storage?.canMove?.()
      if (can && !can.ok) {
        setNote(
          can.reason === 'exporting'
            ? stopText('exporting', '', target)
            : t('A move is already running.')
        )
        return
      }
      const ready = await api.storagePrepare()
      if (!ready.ready) {
        setAnswer((a) => (a ? { ...a, busy: ready.busy } : a))
        return
      }
      const bytes = answer?.bytes ?? info.bytes ?? 0
      setAnswer(null)
      await startMove(info.path, target, bytes)
    } catch (e) {
      setNote(errorText(e))
      await api.storageResume().catch(() => undefined)
    } finally {
      setBusy(false)
    }
  }

  const useExisting = async (path: string): Promise<void> => {
    setBusy(true)
    try {
      await api.storageUse(path)
      await window.studio.storage?.restart()
      window.location.reload()
    } catch (e) {
      setNote(errorText(e))
      setBusy(false)
    }
  }

  const removeOld = async (): Promise<void> => {
    setBusy(true)
    setNote('')
    try {
      const r = await api.storageRemoveOld()
      setNote(
        r.kept.length
          ? fill(t('Freed {size}. Kept {n} file(s) that changed after the move: {names}'), {
              size: gb(r.freed_bytes),
              n: String(r.kept.length),
              names: r.kept.slice(0, 5).join(', ')
            })
          : fill(t('Freed {size}.'), { size: gb(r.freed_bytes) })
      )
      load()
    } catch (e) {
      setNote(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const forgetPartial = async (): Promise<void> => {
    setBusy(true)
    setNote('')
    try {
      await api.storageForgetPartial()
      load()
    } catch (e) {
      setNote(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const stopped = move && (move.state === 'stopped' || move.state === 'start_failed' || move.state === 'copying')
  const oldCopy = move && move.state === 'done' && (move.old_bytes ?? 0) > 0

  return (
    <div className="card space-y-3" aria-label={t('Where Clips Kitty keeps its files')}>
      <h3 className="font-semibold flex items-center gap-1.5">
        {t('Where Clips Kitty keeps its files')}
        <span className="text-muted cursor-help text-xs" title={t(TOOLTIP)} aria-label={t(TOOLTIP)}>
          (i)
        </span>
      </h3>
      <div>
        <p className="text-sm break-all" title={info.path}>
          {info.path}
        </p>
        <p className="text-xs text-muted">
          {info.bytes !== undefined && `${gb(info.bytes)} · `}
          {info.free_bytes !== null &&
            fill(t('Drive {drive} has {free} free'), { drive: info.drive || '', free: gb(info.free_bytes) })}
        </p>
      </div>

      {!answer && (
        <div className="flex flex-wrap items-center gap-2">
          <button
            className="btn-ghost"
            disabled={!canMove || busy || !!stopped}
            title={
              pinnedWhy ||
              (stopped
                ? t('A move stopped part way. Carry on with it or remove its partial copy first.')
                : t('Pick another drive or folder for your clips, videos, projects and AI models.'))
            }
            onClick={choose}
          >
            <Folder className="mr-1.5" />
            {t('Change folder…')}
          </button>
          <button className="btn-ghost" onClick={() => window.studio.storage?.openFolder(info.path)}>
            {t('Open folder')}
          </button>
          {canMove && !info.default && !stopped && (
            <button className="text-xs text-accent underline" disabled={busy} onClick={() => check(info.default_path)}>
              {t('Use the default folder')}
            </button>
          )}
        </div>
      )}

      {stopped && move && !answer && (
        <div className="border-t border-raised/60 pt-2 space-y-2 text-xs">
          <p>
            {move.state === 'start_failed'
              ? fill(t("Clips Kitty couldn't start from {target}, so it went back. Nothing was lost."), {
                  target: move.target
                })
              : fill(t('Moving to {target} stopped at {percent}%.'), {
                  target: move.target,
                  percent: String(move.percent ?? 0)
                })}
          </p>
          {move.state !== 'start_failed' && move.reason && (
            <p className="text-muted">{stopText(move.reason, move.detail, move.target)}</p>
          )}
          <div className="flex gap-2">
            {move.state !== 'start_failed' && (
              <button className="btn-accent !py-1" disabled={busy || !canMove} onClick={() => check(move.target)}>
                {t('Carry on')}
              </button>
            )}
            <button
              className="btn-ghost !py-1"
              disabled={busy}
              title={t('Deletes only the files Clips Kitty copied there. Your files in the current folder are not touched.')}
              onClick={forgetPartial}
            >
              {t('Remove the partial copy')}
            </button>
          </div>
        </div>
      )}

      {oldCopy && move && !answer && (
        <div className="border-t border-raised/60 pt-2 flex items-center gap-2 text-xs">
          <span className="flex-1 min-w-0 truncate" title={move.source}>
            {fill(t('Old copy on {drive} · {size}'), {
              drive: move.source.slice(0, 2),
              size: gb(move.old_bytes)
            })}
          </span>
          <button
            className="btn-ghost !py-1"
            disabled={busy}
            title={t('Deletes the old copy of files that were moved and checked. Anything changed since the move is kept.')}
            onClick={removeOld}
          >
            {busy ? t('Removing…') : t('Remove')}
          </button>
          <button className="btn-ghost !py-1" onClick={() => window.studio.storage?.openFolder(move.source)}>
            {t('Open folder')}
          </button>
        </div>
      )}

      {answer && (
        <div className="border-t border-raised/60 pt-2 space-y-2 text-sm">
          {answer.kind === 'fine' && (
            <>
              <p>
                {fill(t('Move {size} to {target}?'), { size: gb(answer.bytes), target: answer.final })}
              </p>
              <p className="text-xs text-muted">
                {fill(
                  t('Clips Kitty pauses while it copies ({time}). Your files stay where they are until the copy has been checked.'),
                  { time: durationText(answer.seconds) || t('a few minutes') }
                )}
              </p>
              {answer.removable && (
                <p className="text-xs text-muted">{t('Keep this drive plugged in when you use Clips Kitty.')}</p>
              )}
              {answer.busy.length > 0 && <p className="text-xs">{busyText(answer.busy)}</p>}
              <div className="flex gap-2">
                {answer.busy.length > 0 ? (
                  <button className="btn-accent !py-1" disabled={busy} onClick={() => check(answer.final)}>
                    {t('Check again')}
                  </button>
                ) : (
                  <button className="btn-accent !py-1" disabled={busy} onClick={() => go(answer.final)}>
                    {t('Move')}
                  </button>
                )}
                <button className="btn-ghost !py-1" onClick={() => setAnswer(null)}>
                  {t('Cancel')}
                </button>
              </div>
            </>
          )}
          {answer.kind === 'library' && (
            <>
              <p>
                {fill(t('This folder already has a Clips Kitty library (created {date}, {n} clips).'), {
                  date: localDay(answer.library?.created),
                  n: String(answer.library?.clips ?? 0)
                })}
              </p>
              <p className="text-xs text-muted">
                {t('Using it copies nothing. The folder Clips Kitty uses now is left as it is.')}
              </p>
              <div className="flex gap-2">
                <button className="btn-accent !py-1" disabled={busy} onClick={() => useExisting(answer.final)}>
                  {t('Use the files in this folder')}
                </button>
                <button className="btn-ghost !py-1" onClick={() => setAnswer(null)}>
                  {t('Cancel')}
                </button>
              </div>
            </>
          )}
          {(answer.kind === 'refused' || answer.kind === 'older_copy') && (
            <>
              <p className="text-xs">
                {answer.kind === 'older_copy'
                  ? t('That is an older copy of your library. Pick another folder.')
                  : refusalText(answer)}
              </p>
              <div className="flex gap-2">
                <button className="btn-ghost !py-1" disabled={busy} onClick={choose}>
                  {t('Choose another folder')}
                </button>
                <button className="btn-ghost !py-1" onClick={() => setAnswer(null)}>
                  {t('Cancel')}
                </button>
              </div>
            </>
          )}
        </div>
      )}
      {note && <p className="text-xs text-muted">{note}</p>}
    </div>
  )
}
