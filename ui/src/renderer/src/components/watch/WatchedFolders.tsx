import { useCallback, useEffect, useRef, useState } from 'react'
import { api, errorText } from '../../lib/api'
import { getExportFolder } from '../../lib/exportFolder'
import { t } from '../../lib/i18n'
import type { AutomationStatus, WatchedFolder, WatchItem } from '../../lib/types'
import type { WoopAccount } from '../../lib/woopTargets'
import { WOOPSOCIAL_PLATFORMS } from '../../lib/uploadpost'
import { rememberedMaxClips, seedOptions } from '../queue/AddVideos'
import { withoutUnusedMaxClips } from '../queue/MaxClipsField'
import QueueItemSettings from '../queue/QueueItemSettings'
import { ItemRow, relative } from './WatchCard'
import WatchPublishSettings from './WatchPublishSettings'

/** What a recording's status is called. A channel's video has other words. */
const WORDS: Partial<Record<WatchItem['status'], string>> = {
  earlier: 'Already there',
  waiting_for_video: 'Waiting for the recording to finish',
  waiting_for_queue: 'Finished',
  processing: 'Clipping',
  skipped: 'Not clipped',
  error: "Can't be read"
}

const SHOWN = 8
/** The engine hands over at most this many at once. */
const MOST = 200

const small = 'btn-ghost !px-2 !py-1 text-xs'

/** Watched folders: for people who record themselves. OBS or Streamlabs saves
 *  a recording, and it is clipped with the settings its folder has here.
 *
 *  A folder is a watch like a channel's, so its settings, its rows and its
 *  publishing are the channel card's own parts. The engine does the looking
 *  (server/folders.py); this only shows and edits. */
export default function WatchedFolders({
  automation,
  version,
  woop,
  onChanged,
  onOpenInStudio,
  onOpenCreator
}: {
  automation: AutomationStatus | null
  /** Bumped by the page whenever the engine says something moved. */
  version: number
  woop: { ready: boolean; connected: string[]; accounts: WoopAccount[] } | null
  onChanged: () => void
  onOpenInStudio?: (videoId: string) => void
  onOpenCreator?: (creatorId: number) => void
}): JSX.Element {
  const [folders, setFolders] = useState<WatchedFolder[] | null>(null)
  const [adding, setAdding] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [justAdded, setJustAdded] = useState<number | null>(null)

  const load = useCallback(async (): Promise<void> => {
    try {
      setFolders(await api.watchedFolders())
    } catch {
      // The engine restarting; the page's next refresh catches up.
    }
  }, [])
  useEffect(() => {
    void load()
  }, [load, version])

  const add = async (): Promise<void> => {
    setError(null)
    const path = await window.studio.pickRecordingsFolder()
    if (!path) return
    setAdding(true)
    try {
      const added = await api.addFolder({
        path,
        // Never published without being asked at first: a recording can hold
        // anything that was on the screen.
        publish: {
          mode: 'ask',
          platforms: WOOPSOCIAL_PLATFORMS.filter((id) => woop?.connected.includes(id))
        },
        options: withoutUnusedMaxClips({ ...seedOptions(), max_clips: rememberedMaxClips() }),
        export_folder: await getExportFolder()
      })
      if (added.created) setJustAdded(added.id)
      else setError(t('That folder is already watched.'))
      await load()
      onChanged()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setAdding(false)
    }
  }

  return (
    <section id="watched-folders" className="space-y-3" aria-label={t('Watched folders')}>
      <div className="card space-y-2">
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 className="font-semibold">{t('Watched folders')}</h2>
            <p className="text-sm text-muted mt-1 max-w-2xl">
              {t(
                'Do you record with OBS or Streamlabs? Pick the folder your recordings are saved in. When a recording is finished, Clips Kitty clips it by itself.'
              )}
            </p>
            <p className="text-sm text-muted mt-1 max-w-2xl">
              {t(
                'What is in the folder already is only listed. Your recordings are never moved, changed or deleted: Clips Kitty works on a copy.'
              )}
            </p>
          </div>
          <button className="btn-accent shrink-0" disabled={adding} onClick={() => void add()}>
            {adding ? t('Adding…') : t('Add a folder')}
          </button>
        </div>
        {error && <p className="text-sm text-error">{error}</p>}
      </div>
      {automation &&
        (folders ?? []).map((folder) => (
          <FolderCard
            key={folder.id}
            folder={folder}
            automation={automation}
            version={version}
            onChanged={() => {
              void load()
              onChanged()
            }}
            onOpenInStudio={onOpenInStudio}
            onOpenCreator={onOpenCreator}
            justAdded={folder.id === justAdded}
          />
        ))}
    </section>
  )
}

function FolderCard({
  folder,
  automation,
  version,
  onChanged,
  onOpenInStudio,
  onOpenCreator,
  justAdded
}: {
  folder: WatchedFolder
  automation: AutomationStatus
  version: number
  onChanged: () => void
  onOpenInStudio?: (videoId: string) => void
  onOpenCreator?: (creatorId: number) => void
  justAdded: boolean
}): JSX.Element {
  const [list, setList] = useState<{ total: number; items: WatchItem[] } | null>(null)
  const [there, setThere] = useState<{ total: number; items: WatchItem[] } | null>(null)
  const [showThere, setShowThere] = useState(false)
  const [showAll, setShowAll] = useState(false)
  const [openClips, setOpenClips] = useState(justAdded)
  const [openPublish, setOpenPublish] = useState(justAdded)
  const [confirmRemove, setConfirmRemove] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [creator, setCreator] = useState(folder.name)
  const cardRef = useRef<HTMLElement>(null)
  useEffect(() => {
    if (justAdded) cardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [justAdded])

  const load = useCallback(async (): Promise<void> => {
    try {
      const [mine, earlier] = await Promise.all([
        api.folderRecordings(folder.id, false, showAll ? MOST : SHOWN),
        showThere ? api.folderRecordings(folder.id, true, MOST) : Promise.resolve(null)
      ])
      setList(mine)
      setThere(earlier)
    } catch (e) {
      setError(errorText(e))
    }
  }, [folder.id, showAll, showThere])
  useEffect(() => {
    void load()
  }, [load, version])

  const act = async (fn: () => Promise<unknown>): Promise<void> => {
    setBusy(true)
    setError(null)
    try {
      await fn()
      await load()
      onChanged()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const saveCreator = (): void => {
    if (creator.trim() !== folder.name) {
      void act(() => api.patchWatch(folder.id, { name: creator.trim() }))
    }
  }

  const earlier = folder.counts.baseline ?? 0
  const preset = automation.presets.find((p) => p.id === folder.preset)
  const row = (item: WatchItem): JSX.Element => (
    <ItemRow key={item.id} item={item} busy={busy} act={act} onOpenInStudio={onOpenInStudio} words={WORDS} />
  )

  return (
    <section ref={cardRef} className="card space-y-3" aria-label={folder.folder}>
      <div className="flex items-start gap-3 flex-wrap">
        <div className="min-w-0 flex-1">
          <h3 className="font-semibold truncate flex items-center gap-2">
            {folder.folder}
            {folder.enabled && !folder.last_error && (
              <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-success bg-success/10 rounded-full px-2 py-0.5">
                <span className="size-1.5 rounded-full bg-success animate-pulse" aria-hidden />
                {t('Watching')}
              </span>
            )}
          </h3>
          <p className="text-xs text-muted truncate" title={folder.path}>
            {folder.path}
          </p>
          <p className="text-xs text-muted">
            {!folder.enabled
              ? t('Off. New recordings are not clipped.')
              : folder.looked_at
                ? `${t('Checked')} ${relative(folder.looked_at)}`
                : ''}
          </p>
        </div>
        <div className="ml-auto flex items-center gap-2 flex-wrap">
          <label
            className="inline-flex items-center gap-2 text-sm"
            title={t('On: new recordings in this folder are clipped. What is already there when you switch it on is only listed.')}
          >
            <input
              type="checkbox"
              className="size-4 accent-[#38BDF8]"
              checked={folder.enabled}
              disabled={busy}
              onChange={(e) => void act(() => api.patchWatch(folder.id, { enabled: e.target.checked }))}
              aria-label={`${t('Watch this folder')}: ${folder.folder}`}
            />
            {folder.enabled ? t('On') : t('Off')}
          </label>
          {confirmRemove ? (
            <span className="flex items-center gap-1.5">
              <span className="text-xs text-muted">{t('Stop watching it? Your recordings and clips stay.')}</span>
              <button
                className={`${small} text-error`}
                disabled={busy}
                onClick={() =>
                  void (async () => {
                    setBusy(true)
                    try {
                      await api.deleteWatch(folder.id)
                      onChanged()
                    } catch (e) {
                      setError(errorText(e))
                      setBusy(false)
                    }
                  })()
                }
              >
                {t('Remove')}
              </button>
              <button className={small} onClick={() => setConfirmRemove(false)}>
                {t('Cancel')}
              </button>
            </span>
          ) : (
            <button className={small} onClick={() => setConfirmRemove(true)}>
              {t('Remove')}
            </button>
          )}
        </div>
      </div>

      {folder.last_error && <p className="text-sm text-error">{t(folder.last_error)}</p>}

      <div className="flex items-center gap-2 flex-wrap">
        <button className={small} aria-expanded={openClips} onClick={() => setOpenClips(!openClips)}>
          {t('Clip settings')} {openClips ? '▾' : '▸'}
        </button>
        <button className={small} aria-expanded={openPublish} onClick={() => setOpenPublish(!openPublish)}>
          {t('Publishing')}:{' '}
          {t(folder.publish.mode === 'auto' ? 'Automatic' : folder.publish.mode === 'ask' ? 'Ask first' : 'Off')}{' '}
          {openPublish ? '▾' : '▸'}
        </button>
        <label
          className="inline-flex items-center gap-2 text-sm ml-auto"
          title={t('Whose recordings these are. Clips Kitty then learns about them, as it does for a channel. You can leave it empty.')}
        >
          <span className="text-xs text-muted">{t('Creator (optional)')}</span>
          <input
            className="input !w-48 !py-1 text-sm"
            value={creator}
            maxLength={100}
            onChange={(e) => setCreator(e.target.value)}
            onBlur={saveCreator}
            onKeyDown={(e) => {
              if (e.key === 'Enter') e.currentTarget.blur()
            }}
          />
          {folder.creator && onOpenCreator && (
            <button className={small} onClick={() => folder.creator && onOpenCreator(folder.creator.id)}>
              {t('Open in Creators')} →
            </button>
          )}
        </label>
      </div>

      {openClips && (
        <div className="space-y-2">
          <label className="text-sm flex items-center gap-3 flex-wrap mt-3">
            <span className="label">{t('Preset')}</span>
            <select
              className="input !w-56"
              value={folder.preset}
              disabled={busy}
              onChange={(e) => void act(() => api.patchWatch(folder.id, { preset: e.target.value }))}
            >
              {automation.presets.map((p) => (
                <option key={p.id} value={p.id} title={p.description}>
                  {t(p.name)}
                </option>
              ))}
            </select>
          </label>
          <QueueItemSettings
            key={`folder-${folder.id}`}
            job={{ id: folder.id, settings: folder.options }}
            heading="Settings for every recording in this folder"
            autoSave
            save={(patch) => api.patchWatch(folder.id, { options: patch })}
            onSaved={onChanged}
            channel={{
              mode: folder.publish.mode,
              max_posts: folder.publish.max_posts,
              presetLongform: Boolean(preset?.options?.longform),
              presetLongformMode: preset?.options?.longform?.mode
            }}
          />
        </div>
      )}
      {openPublish && <WatchPublishSettings watch={folder} onSaved={onChanged} />}

      {error && <p className="text-sm text-error">{error}</p>}

      <div className="space-y-2">
        {list === null ? (
          <p className="text-sm text-muted">{t('Loading…')}</p>
        ) : list.total === 0 ? (
          <p className="text-sm text-muted">{t('No new recordings yet. The next one shows up here.')}</p>
        ) : (
          list.items.map(row)
        )}
        <div className="flex gap-3 flex-wrap">
          {list !== null && list.total > SHOWN && (
            <button className={small} onClick={() => setShowAll(!showAll)}>
              {showAll ? t('Show fewer') : `${t('Show all')} (${list.total})`}
            </button>
          )}
          {earlier > 0 && (
            <button
              className={small}
              aria-expanded={showThere}
              onClick={() => setShowThere(!showThere)}
              title={t('Recordings that were in the folder when you switched it on. They are clipped only when you press Clip this.')}
            >
              {t('Already there')} ({earlier}) {showThere ? '▾' : '▸'}
            </button>
          )}
        </div>
        {showThere && there && (
          <>
            {folder.publish.mode === 'auto' && (
              <p className="text-xs text-warn">
                {t('Publishing is on Automatic: the clips of a recording you press Clip this on are posted without asking you.')}
              </p>
            )}
            {there.items.map(row)}
            {there.total > there.items.length && (
              <p className="text-xs text-muted">
                {t('Only the newest are shown. For an older one, use Upload video file on the Dashboard.')}
              </p>
            )}
          </>
        )}
      </div>
    </section>
  )
}
