// Settings > "Where Clips Kitty keeps its files" (#313): one folder for
// everything Clips Kitty makes and downloads, and a way to move it to
// another drive. The move itself runs in the main process with the engine
// stopped; StorageGate shows it full-window.
import { useEffect, useId, useRef, useState } from 'react'
import { api, errorText, type StorageCheck, type StorageLocation } from '../lib/api'
import { t } from '../lib/i18n'
import {
  busyText,
  durationText,
  gb,
  isNoSpace,
  keptText,
  localDay,
  refusalText,
  startMove,
  stopText,
  STORAGE_CARD_EVENT,
  takeStorageCard
} from '../lib/storageLocation'
import { Folder } from './icons'

const TOOLTIP =
  "Everything Clips Kitty makes and downloads is kept here: your clips, source videos, editor projects, AI models and your library. Clips Kitty Editor's own downloads (its speech, voice and cut-out models and its sounds) move with it. Pick another drive if C: is running out of space. Exported clips keep going to your export folder below. Files in a folder you pick stay on this PC even if you uninstall Clips Kitty."

// The free space shown is read again this often while Settings is open.
const FREE_EVERY_MS = 15000

const samePath = (a: string, b: string): boolean =>
  a.replace(/[\\/]+$/, '').toLowerCase() === b.replace(/[\\/]+$/, '').toLowerCase()

function fill(text: string, values: Record<string, string>): string {
  return text.replace(/\{(\w+)\}/g, (_m, k: string) => values[k] ?? '')
}

export default function StorageLocationCard(): JSX.Element | null {
  const [info, setInfo] = useState<StorageLocation | null>(null)
  const [answer, setAnswer] = useState<StorageCheck | null>(null)
  const [busy, setBusy] = useState(false)
  // What the card is doing while busy, said in the live region below.
  const [doing, setDoing] = useState('')
  const [note, setNote] = useState('')
  const [explain, setExplain] = useState(false)
  // The folder last picked, to say when the files go into a folder inside it.
  const [picked, setPicked] = useState('')
  const card = useRef<HTMLDivElement>(null)
  const changeButton = useRef<HTMLButtonElement>(null)
  const answerBox = useRef<HTMLDivElement>(null)
  const explainId = useId()

  const load = (): void => {
    api.storageLocation(true).then(setInfo).catch(() => setInfo(null))
  }
  useEffect(load, [])

  // The drive's free space goes stale while Settings stays open (other
  // programs write too): read it again now and then, without measuring the
  // whole folder again.
  useEffect(() => {
    const fresh = (): void => {
      api
        .storageLocation(false)
        .then((now) => setInfo((was) => (was ? { ...was, free_bytes: now.free_bytes, drive: now.drive } : was)))
        .catch(() => undefined)
    }
    const id = setInterval(fresh, FREE_EVERY_MS)
    window.addEventListener('focus', fresh)
    return () => {
      clearInterval(id)
      window.removeEventListener('focus', fresh)
    }
  }, [])

  // Asked for from elsewhere (the Dashboard's Storage line, the Storage
  // card, OK after a move stopped): show it and start the keyboard there.
  useEffect(() => {
    if (!info) return
    const show = (): void => {
      if (!takeStorageCard()) return
      card.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      card.current?.focus({ preventScroll: true })
    }
    show()
    window.addEventListener(STORAGE_CARD_EVENT, show)
    return () => window.removeEventListener(STORAGE_CARD_EVENT, show)
  }, [!!info])

  // A confirm that opens takes the keyboard; closing it gives it back to
  // "Change folder…".
  useEffect(() => {
    if (answer) answerBox.current?.querySelector<HTMLButtonElement>('button:not([disabled])')?.focus()
  }, [answer?.kind, answer?.final])
  const closeAnswer = (): void => {
    setAnswer(null)
    setTimeout(() => changeButton.current?.focus(), 0)
  }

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
    setPicked(path)
    setBusy(true)
    setDoing(t('Checking the folder…'))
    setNote('')
    try {
      setAnswer(await api.storageCheck(path))
    } catch (e) {
      setNote(errorText(e))
    } finally {
      setBusy(false)
      setDoing('')
    }
  }

  const choose = async (): Promise<void> => {
    const folder = await window.studio.storage?.pickFolder('move')
    if (folder) await check(folder)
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
      const seconds = answer?.seconds ?? null
      const toDefault = !!answer?.default
      setAnswer(null)
      await startMove(info.path, target, bytes, { seconds, toDefault })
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
    setDoing(t('Removing…'))
    setNote('')
    try {
      const r = await api.storageRemoveOld()
      setNote(
        r.kept.length
          ? fill(t('Freed {size}. Kept {n} file(s) that changed after the move or are still in use: {names}'), {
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
      setDoing('')
    }
  }

  const forgetPartial = async (): Promise<void> => {
    setBusy(true)
    setDoing(t('Removing…'))
    setNote('')
    try {
      const r = await api.storageForgetPartial()
      setNote(
        r.kept
          ? fill(t('Removed the partial copy. Files that may be your only copy are kept in {folder}.'), { folder: r.kept })
          : t('Removed the partial copy. Your files are where they were.')
      )
      load()
    } catch (e) {
      setNote(errorText(e))
    } finally {
      setBusy(false)
      setDoing('')
    }
  }

  const stopped = move && (move.state === 'stopped' || move.state === 'start_failed' || move.state === 'copying')
  const oldCopy = move && move.state === 'done' && (move.old_bytes ?? 0) > 0
  const stoppedForSpace = !!move && (move.reason === 'no_space' || (move.reason === 'copy_error' && isNoSpace(move.detail)))

  return (
    <div
      ref={card}
      tabIndex={-1}
      className="card space-y-3 outline-none"
      aria-label={t('Where Clips Kitty keeps its files')}
    >
      <h3 className="font-semibold flex items-center gap-1.5">
        {t('Where Clips Kitty keeps its files')}
        <button
          type="button"
          className="text-muted cursor-help text-xs"
          title={t(TOOLTIP)}
          aria-label={t('What is kept here?')}
          aria-expanded={explain}
          aria-controls={explainId}
          onClick={() => setExplain((v) => !v)}
        >
          (i)
        </button>
      </h3>
      {explain && (
        <p id={explainId} className="text-xs text-muted">
          {t(TOOLTIP)}
        </p>
      )}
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
            ref={changeButton}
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
          <button
            className="btn-ghost"
            title={fill(t('Opens {path} in File Explorer.'), { path: info.path })}
            onClick={() => window.studio.storage?.openFolder(info.path)}
          >
            {t('Open folder')}
          </button>
          {canMove && !info.default && !stopped && (
            <button
              className="text-xs text-accent underline"
              disabled={busy}
              title={fill(
                t('Moves your files back to {path}, where Clips Kitty keeps them when nothing else is chosen. Files still there from before are reused, not copied again.'),
                { path: info.default_path }
              )}
              onClick={() => check(info.default_path)}
            >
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
              <button
                className="btn-accent !py-1"
                disabled={busy || !canMove}
                title={
                  stoppedForSpace
                    ? t('Free up space on that drive first, or the move stops again.')
                    : t('Copies the rest. Files already copied are not copied again.')
                }
                onClick={() => check(move.target)}
              >
                {busy && doing === t('Checking the folder…') ? t('Checking…') : t('Carry on')}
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
          <button
            className="btn-ghost !py-1"
            title={fill(t('Opens the old copy in File Explorer: {path}'), { path: move.source })}
            onClick={() => window.studio.storage?.openFolder(move.source)}
          >
            {t('Open old copy')}
          </button>
        </div>
      )}
      {move?.state === 'done' && move.kept && !answer && (
        <p className="text-xs text-muted break-words">{keptText(move.kept)}</p>
      )}

      <div aria-live="polite" className="space-y-2">
      {answer && (
        <div
          ref={answerBox}
          role="group"
          aria-label={t('Move your files')}
          className="border-t border-raised/60 pt-2 space-y-2 text-sm"
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.stopPropagation()
              closeAnswer()
            }
          }}
        >
          {answer.kind === 'fine' && (
            <>
              <p>
                {fill(t('Move {size} to {target}?'), { size: gb(answer.bytes), target: answer.final })}
              </p>
              <p className="text-xs text-muted">
                {t('This moves your clips, source videos, editor projects, AI models and what the editor downloaded. The queue, scheduled posts and watched channels wait until it is done.')}
              </p>
              {answer.copy_bytes !== undefined &&
                answer.bytes !== undefined &&
                answer.copy_bytes < answer.bytes && (
                  <p className="text-xs text-muted">
                    {answer.copy_bytes === 0
                      ? t('Every file is already there from before, so nothing has to be copied again.')
                      : fill(t('Most files are already there from before, so only {size} is copied.'), {
                          size: gb(answer.copy_bytes)
                        })}
                  </p>
                )}
              {picked && !samePath(picked, answer.final) && !answer.default && (
                <p className="text-xs text-muted">
                  {t('Clips Kitty keeps its files in a folder of their own inside the one you picked.')}
                </p>
              )}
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
                <button className="btn-ghost !py-1" onClick={closeAnswer}>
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
              {(answer.only_here ?? 0) > 0 && (
                <p className="text-xs">
                  {fill(
                    t('{n} clip(s) are only in the folder used now and will not be in the list there. They are not deleted: to see them again, pick {path} here.'),
                    { n: String(answer.only_here), path: info.path }
                  )}
                </p>
              )}
              <div className="flex gap-2">
                <button className="btn-accent !py-1" disabled={busy} onClick={() => useExisting(answer.final)}>
                  {t('Use the files in this folder')}
                </button>
                <button className="btn-ghost !py-1" onClick={closeAnswer}>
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
                <button className="btn-ghost !py-1" onClick={closeAnswer}>
                  {t('Cancel')}
                </button>
              </div>
            </>
          )}
        </div>
      )}
      {doing && <p className="text-xs text-muted">{doing}</p>}
      {note && <p className="text-xs text-muted">{note}</p>}
      </div>
    </div>
  )
}
