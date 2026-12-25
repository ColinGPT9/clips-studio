// Full-window screens for "Where Clips Kitty keeps its files" (#313), above
// the whole app:
//
// * "Moving your files": while the engine is stopped for a move, nothing in
//   the app may call it, so the app itself is not shown.
// * Done: the files are in the new folder; remove the old copy or keep it.
// * "One moment": the app ended during a move and was opened again at once.
// * "Clips Kitty can't find its files": a moved folder's drive is missing at
//   start. Electron did not start the engine (ui/src/main/storageMove.ts).
import { useEffect, useId, useRef, useState, useSyncExternalStore, type ReactNode } from 'react'
import { api, errorText } from '../lib/api'
import { t } from '../lib/i18n'
import {
  closeMove,
  filesText,
  gb,
  keptText,
  leftText,
  localDay,
  moveState,
  openStorageCard,
  stopText,
  subscribeMove
} from '../lib/storageLocation'
import { useEditorCover } from '../lib/editorCover'

function fill(text: string, values: Record<string, string>): string {
  return text.replace(/\{(\w+)\}/g, (_m, k: string) => values[k] ?? '')
}

function Screen({ title, children }: { title: ReactNode; children: ReactNode }): JSX.Element {
  // Clips Kitty Editor is a window of its own over the page: hidden while
  // this is shown (lib/editorCover.ts).
  useEditorCover(true)
  const box = useRef<HTMLDivElement>(null)
  const heading = useId()
  // A screen reader hears that a dialog opened, and the keyboard starts on
  // its first button.
  // A button that deletes nothing goes first where there is one.
  useEffect(() => {
    const first =
      box.current?.querySelector<HTMLButtonElement>('button[data-autofocus]:not([disabled])') ??
      box.current?.querySelector<HTMLButtonElement>('button:not([disabled])')
    first?.focus()
  }, [])
  return (
    <div className="fixed inset-0 z-[100] bg-base flex items-center justify-center p-8">
      <div
        ref={box}
        role="dialog"
        aria-modal="true"
        aria-labelledby={heading}
        className="card max-w-lg w-full space-y-4"
      >
        <h2 id={heading} className="text-xl font-bold">
          {title}
        </h2>
        {children}
      </div>
    </div>
  )
}

function Moving(): JSX.Element {
  const move = useSyncExternalStore(subscribeMove, moveState)
  const p = move.progress ?? {}
  const done = Number(p.done_bytes ?? 0)
  const total = Number(p.total_bytes ?? move.bytes ?? 0)
  const doneFiles = Number(p.done_files ?? 0)
  const totalFiles = Number(p.total_files ?? 0)
  const phase = String(p.phase ?? '')
  // Every file is copied by the time its paths are updated and it switches,
  // so the bar shows full then; the check of the copy has a bar of its own.
  const copied = phase === 'paths' || phase === 'switch' || phase === 'starting' || phase === 'database'
  const pct =
    phase === 'paths'
      ? totalFiles > 0
        ? Math.min(100, Math.round((100 * doneFiles) / totalFiles))
        : 100
      : copied
        ? 100
        : total > 0
          ? Math.min(100, Math.round((100 * done) / total))
          : 0
  const timed = phase === 'copy' || phase === 'verify' || phase === 'paths'
  const left = timed ? leftText(p.eta_s) : ''
  const working = timed && !left ? t('Working out the time left…') : ''
  // Longer than the confirm said: say why, so nobody thinks it is stuck.
  const said = move.seconds ? move.seconds[1] : null
  const slower = phase === 'copy' && typeof p.eta_s === 'number' && said !== null && p.eta_s > said
  const line =
    phase === 'starting'
      ? move.toDefault
        ? t('Starting Clips Kitty from the default folder…')
        : t('Starting Clips Kitty from the new folder…')
      : phase === 'verify'
        ? fill(t('Checking the copy… {done} of {total}'), { done: gb(done), total: gb(total) })
        : phase === 'paths'
          ? t('Updating your projects for the new folder…')
          : phase === 'database' || phase === 'switch'
            ? t('Checking the copy…')
            : phase === 'closing'
              ? t('Waiting for Clips Kitty Editor to save and close…')
              : phase === 'measure' || !phase
                ? t('Counting your files…')
                : fill(t('Moving your files… {done} of {total}'), { done: gb(done), total: gb(total) })
  return (
    <Screen title={t('Moving your files')}>
      <p className="text-sm" aria-live="polite">
        {line}
      </p>
      <div className="h-2 rounded bg-raised overflow-hidden" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        <div className="h-full bg-accent transition-all" style={{ width: `${pct}%` }} />
      </div>
      <p className="text-xs text-muted tabular-nums">
        {[totalFiles > 0 && timed ? filesText(doneFiles, totalFiles) : '', left || working].filter(Boolean).join(' · ')}
      </p>
      {slower && (
        <p className="text-xs">
          {t('This takes longer than first thought, because of many small files or a slower drive. It is still working.')}
        </p>
      )}
      <p className="text-xs text-muted">{t('Keep the PC on and the drive plugged in until this finishes.')}</p>
      <button className="btn-ghost" disabled={phase === 'starting'} onClick={() => window.studio.storage?.stop()}>
        {t('Stop')}
      </button>
    </Screen>
  )
}

function Finished(): JSX.Element {
  const move = useSyncExternalStore(subscribeMove, moveState)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const close = (): void => {
    closeMove()
    window.location.reload()
  }
  if (move.phase === 'done') {
    return (
      <Screen title={fill(t('Your files are now in {target}.'), { target: move.target })}>
        <p className="text-sm">
          {fill(t('Remove the old copy from {drive} to free {size}?'), {
            drive: move.source.slice(0, 2),
            size: gb(move.bytes)
          })}
        </p>
        <p className="text-xs text-muted">
          {t('Only files that were copied and checked are removed. Anything changed since the move is kept.')}
        </p>
        {move.result?.kept && <p className="text-xs break-words">{keptText(move.result.kept)}</p>}
        {note && <p className="text-xs">{note}</p>}
        <div className="flex gap-2">
          {!note && (
            <button
              className="btn-accent"
              disabled={busy}
              onClick={async () => {
                setBusy(true)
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
                } catch (e) {
                  setNote(errorText(e))
                } finally {
                  setBusy(false)
                }
              }}
            >
              {busy ? t('Removing…') : t('Remove old copy')}
            </button>
          )}
          <button className="btn-ghost" data-autofocus disabled={busy} onClick={close}>
            {note ? t('Done') : t('Keep it for now')}
          </button>
        </div>
      </Screen>
    )
  }
  if (move.phase === 'went_back') {
    return (
      <Screen title={t('Your files were not moved')}>
        <p className="text-sm">
          {fill(t("Clips Kitty couldn't start from {target}, so it went back to {drive}. Nothing was lost."), {
            target: move.target,
            drive: move.source.slice(0, 2)
          })}
        </p>
        <button className="btn-ghost" onClick={close}>
          {t('OK')}
        </button>
      </Screen>
    )
  }
  return (
    <Screen title={t('The move stopped')}>
      <p className="text-sm">{stopText(move.result?.reason, move.result?.detail, move.target)}</p>
      {move.result?.reason !== 'editor_open' && (
        <p className="text-xs text-muted">
          {t('Settings shows Carry on and Remove the partial copy under Where Clips Kitty keeps its files.')}
        </p>
      )}
      <button
        className="btn-ghost"
        onClick={() => {
          // Straight to the card that offers Carry on (it survives the reload).
          openStorageCard()
          close()
        }}
      >
        {t('Open Settings')}
      </button>
    </Screen>
  )
}

function Notice({ kept, target, onClose }: { kept: boolean; target: string; onClose: () => void }): JSX.Element {
  useEditorCover(true)
  return (
    <div className="fixed top-0 inset-x-0 z-[90] bg-raised text-sm px-4 py-2 flex items-center gap-3">
      <span className="flex-1">
        {fill(
          kept
            ? t('Your drive was missing, so what the stopped move had already copied is kept in {target}.')
            : t("Clips Kitty couldn't start from {target}, so it went back. Nothing was lost."),
          { target }
        )}
      </span>
      <button className="btn-ghost !py-1" onClick={onClose}>
        {t('OK')}
      </button>
    </div>
  )
}

/** Clips Kitty ended during a move and was opened again while the move is
 *  still stopping: it starts by itself in a moment. */
function Stopping(): JSX.Element {
  return (
    <Screen title={t('One moment')}>
      <p className="text-sm" aria-live="polite">
        {t('Clips Kitty was closed while it moved your files. The move is stopping, then Clips Kitty starts. Your files are safe.')}
      </p>
    </Screen>
  )
}

function Missing({ status, onFixed }: { status: StorageIpcStatus; onFixed: () => void }): JSX.Element {
  const problem = status.problem!
  const [note, setNote] = useState('')
  const [other, setOther] = useState<string | null>(null)
  const [emptyAsk, setEmptyAsk] = useState(false)
  const [olderAsk, setOlderAsk] = useState(false)
  // Taking back a move that stopped part way can take a moment.
  const [working, setWorking] = useState(false)
  const start = async (how: () => Promise<boolean> | undefined): Promise<void> => {
    setWorking(true)
    setNote(t('One moment…'))
    if (await how()) onFixed()
    else {
      setWorking(false)
      setNote(t('Those files could not be used.'))
    }
  }
  const storage = window.studio.storage!
  const heading =
    problem.status === 'other_library'
      ? t('That folder has a different Clips Kitty library')
      : problem.status === 'older_copy'
        ? t('That folder has an older copy of your library')
        : t("Clips Kitty can't find its files")
  return (
    <Screen title={heading}>
      <p className="text-sm">
        {fill(t('They are in {path}. If that drive is unplugged, plug it in and press Try again.'), {
          path: problem.path
        })}
      </p>
      {problem.found && (
        <div className="flex items-center gap-2 text-sm">
          <span className="flex-1">
            {fill(t('Found your files on {drive}.'), { drive: problem.found.slice(0, 2) })}
          </span>
          <button
            className="btn-accent !py-1"
            onClick={async () => ((await storage.useFound()) ? onFixed() : setNote(t('Those files could not be used.')))}
          >
            {t('Use them')}
          </button>
        </div>
      )}
      {!problem.found && problem.older && (
        <div className="space-y-2">
          <p className="text-xs text-muted">
            {fill(t('There is an older copy on {drive} from {date}. Your newer files are on the missing drive.'), {
              drive: problem.older.path.slice(0, 2),
              date: localDay(problem.older.created)
            })}
          </p>
          {storage.useOlder &&
            (olderAsk ? (
              <div className="flex items-center gap-2 text-xs">
                <span className="flex-1">
                  {t(
                    'Clips made after that are on the missing drive. They are not deleted: plug the drive in later and pick that folder in Settings to use them again. New clips you make now stay in this copy.'
                  )}
                </span>
                <button
                  className="btn-accent !py-1"
                  disabled={working}
                  onClick={() => start(() => storage.useOlder?.())}
                >
                  {t('Use it')}
                </button>
                <button className="btn-ghost !py-1" onClick={() => setOlderAsk(false)}>
                  {t('Cancel')}
                </button>
              </div>
            ) : (
              <button
                className="btn-ghost !py-1 text-xs"
                title={t('Your newer files on the missing drive are not touched.')}
                onClick={() => setOlderAsk(true)}
              >
                {fill(t('Use the older copy from {date}'), { date: localDay(problem.older.created) })}
              </button>
            ))}
        </div>
      )}
      {other && (
        <div className="flex items-center gap-2 text-sm">
          <span className="flex-1">{t('This is a different library. Use it?')}</span>
          <button
            className="btn-accent !py-1"
            onClick={async () => ((await storage.usePicked(true)).ok ? onFixed() : setNote(t('Those files could not be used.')))}
          >
            {t('Use it')}
          </button>
        </div>
      )}
      {note && (
        <p className="text-xs" aria-live="polite">
          {note}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <button
          className="btn-accent"
          disabled={working}
          onClick={async () => ((await storage.tryAgain()) ? onFixed() : setNote(t('Still not found.')))}
        >
          {t('Try again')}
        </button>
        <button
          className="btn-ghost"
          disabled={working}
          onClick={async () => {
            setNote('')
            setOther(null)
            if (!(await storage.pickFolder('find'))) return
            const r = await storage.usePicked(false)
            if (r.ok) onFixed()
            else if (r.why === 'other') setOther(r.path ?? '')
            else if (r.why === 'older')
              setNote(t('That is an older copy of your library. Your newer files are on the missing drive.'))
            else setNote(t('That folder has no Clips Kitty files.'))
          }}
        >
          {t('Find my files…')}
        </button>
        <button className="btn-ghost" onClick={() => window.close()}>
          {t('Quit')}
        </button>
      </div>
      <div className="border-t border-raised/60 pt-2 text-xs">
        {emptyAsk ? (
          <div className="flex items-center gap-2">
            <span className="flex-1">
              {t('Start again with no clips? Your files stay where they are and can be found again later.')}
            </span>
            <button className="btn-ghost !py-1" disabled={working} onClick={() => start(() => storage.startEmpty())}>
              {t('Start empty')}
            </button>
            <button className="btn-ghost !py-1" onClick={() => setEmptyAsk(false)}>
              {t('Cancel')}
            </button>
          </div>
        ) : (
          <button className="text-muted underline" onClick={() => setEmptyAsk(true)}>
            {t('Start with an empty library in the default folder')}
          </button>
        )}
      </div>
    </Screen>
  )
}

/** Wraps the app: shows the screens above instead of it when needed. */
export default function StorageGate({ children }: { children: ReactNode }): JSX.Element {
  const move = useSyncExternalStore(subscribeMove, moveState)
  const [status, setStatus] = useState<StorageIpcStatus | null>(null)
  const storage = window.studio?.storage

  useEffect(() => {
    if (!storage) return
    const load = (): void => {
      storage.status().then(setStatus).catch(() => setStatus(null))
    }
    load()
    return storage.onProblem(load)
  }, [storage])

  if (move.phase === 'moving') return <Moving />
  if (move.phase !== 'idle') return <Finished />
  if (status?.waiting) return <Stopping />
  if (status?.problem) return <Missing status={status} onFixed={() => window.location.reload()} />
  return (
    <>
      {status?.notice && (
        <Notice
          kept={status.notice.kind === 'kept'}
          target={status.notice.target}
          onClose={() => {
            void storage?.dismissNotice()
            setStatus({ ...status, notice: null })
          }}
        />
      )}
      {children}
    </>
  )
}
