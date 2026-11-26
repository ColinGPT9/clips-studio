import { useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'
import { noticeText } from '../lib/projectExportPrompt'
import { getExportFolder, pickExportFolder, setExportFolder } from '../lib/exportFolder'
import { Folder, Scissors } from './icons'
import ExportProgress from './ExportProgress'
import type { Clip, PluginNote } from '../lib/types'
import { t } from '../lib/i18n'
import { sportMoment } from '../lib/sports'
import { suggestionLine } from '../lib/editSuggestions'
import { clipExports, isActive, jobKey } from '../lib/exportJobs'
import type { ExportTracker } from '../lib/useExportJobs'

const CHANNELS = ['text', 'audio', 'visual', 'reaction', 'engagement'] as const

/** A clip's plugin notes, one line per plugin (and version), in the order they came. */
function pluginNotes(notes: PluginNote[] | undefined): { key: string; who: string; texts: string[] }[] {
  const out: { key: string; who: string; texts: string[] }[] = []
  for (const n of notes ?? []) {
    if (!n?.text) continue
    const key = `${n.plugin}@${n.version ?? ''}`
    const line = out.find((l) => l.key === key)
    if (line) line.texts.push(n.text)
    else out.push({ key, who: `${n.name || n.plugin}${n.version ? ` ${n.version}` : ''}`, texts: [n.text] })
  }
  return out
}

export default function ClipEditor({
  clip,
  onChanged,
  onEdit,
  editReady,
  onPublish,
  exports
}: {
  clip: Clip
  onChanged: () => void
  /** Open this clip in Clips Kitty Editor (KC: the one editor). */
  onEdit: () => void
  /** False while the editor is not found: Edit is off and says why. */
  editReady: boolean
  /** Publish this one clip. Always given on the Clips page, as on the
   *  Editor page: with nothing set up, its window says how to connect an
   *  account. */
  onPublish?: () => void
  /** Exports made in the background (Settings → Export set to anything but
   *  Original), so this clip's progress and result show under its buttons. */
  exports?: ExportTracker
}): JSX.Element {
  const [title, setTitle] = useState(clip.title)
  const [description, setDescription] = useState(clip.description)
  const [hashtags, setHashtags] = useState(clip.hashtags.join(' '))
  const [start, setStart] = useState(clip.start_s)
  const [end, setEnd] = useState(clip.end_s)
  const [folder, setFolder] = useState('')

  // Default the export destination to the remembered folder / OS Downloads.
  useEffect(() => {
    getExportFolder().then(setFolder)
  }, [])
  const [busy, setBusy] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    setTitle(clip.title)
    setDescription(clip.description)
    setHashtags(clip.hashtags.join(' '))
    setStart(clip.start_s)
    setEnd(clip.end_s)
    setNotice(null)
  }, [clip.id])

  const flash = (msg: string): void => {
    setNotice(msg)
    setTimeout(() => setNotice(null), 4000)
  }

  const run = async (label: string, fn: () => Promise<void>): Promise<void> => {
    setBusy(label)
    try {
      await fn()
    } catch (e) {
      flash(noticeText(e, 'Error: '))
    } finally {
      setBusy(null)
    }
  }

  const saveMetadata = (): Promise<void> =>
    run('save', async () => {
      await api.patchClip(clip.id, {
        title,
        description,
        hashtags: hashtags.split(/\s+/).filter(Boolean)
      })
      flash('Saved')
      onChanged()
    })

  const rerender = (): Promise<void> =>
    run('render', async () => {
      const range = start !== clip.start_s || end !== clip.end_s ? { start, end } : undefined
      await api.rerenderClip(clip.id, range)
      flash('Re-render queued — watch the Dashboard activity feed')
    })

  // This clip's exports in the background: the last one this window started,
  // as soon as it is finished (whatever else is still exporting the clip),
  // and every one waiting or running; see clipExports.
  const clipJobs = exports ? clipExports(exports.jobs.values(), clip.id, exports.started) : []
  const exporting = clipJobs.some(isActive)
  // The bar goes under the buttons, which can sit at the bottom of the
  // panel: brought into view when an export starts, not when a clip is picked,
  // with room below it (scroll-mb-4) rather than flush against the edge.
  const progressRow = useRef<HTMLDivElement>(null)
  const [showProgress, setShowProgress] = useState(0)
  useEffect(() => {
    if (showProgress) progressRow.current?.scrollIntoView({ block: 'nearest' })
  }, [showProgress])

  const exportOne = (): Promise<void> =>
    run('export', async () => {
      // With the preset chosen in Settings → Export: Original copies the file
      // here and now, exactly as before; anything else is made in the
      // background, and its progress shows below.
      const res = await api.exportClip(clip.id, folder)
      if (res.jobs?.length) {
        exports?.start(res.jobs)
        setShowProgress((n) => n + 1)
        return
      }
      flash(res.exported.length ? `Exported: ${res.exported[0]}` : 'Nothing exported')
      onChanged() // exporting stars the clip; show it on its card
    })

  return (
    <div className="card space-y-4">
      <video
        key={clip.id}
        src={api.mediaUrl(clip.id, clip.media_version)}
        controls
        aria-label={`Preview of clip: ${clip.title || clip.hook || 'untitled'}. Captions are burned into the video.`}
        className="w-full rounded-lg bg-base max-h-96"
      />

      {/* One Edit: Clips Kitty Editor (KC). Off, not hidden, while the
          editor is not found, so its tooltip can say why. */}
      <button
        onClick={editReady ? onEdit : undefined}
        aria-disabled={!editReady}
        className="btn-accent w-full !py-3 text-base font-semibold aria-disabled:opacity-50 aria-disabled:cursor-not-allowed"
        title={
          editReady
            ? t('Open this clip in Clips Kitty Editor: cut, captions, text, music, colour and more. Subtitles and dubbing are in the editor’s Text & Captions, under Other languages.')
            : t('Clips Kitty Editor wasn’t found with this copy of Clips Kitty, so clips can’t be edited here.')
        }
      >
        <span className="inline-flex items-center gap-2 justify-center">
          <Scissors size={16} /> {t('Edit')}
        </span>
      </button>

      <div className="flex gap-2 flex-wrap text-xs items-center">
        {CHANNELS.map((ch) => (
          <span key={ch} className="bg-raised px-2 py-1 rounded-md text-muted">
            {ch} <span className="text-ink font-semibold">{clip.scores[ch] ?? '–'}</span>
          </span>
        ))}
        {clip.scores.game != null && (
          // A match is scored with the same evidence a gaming stream gets.
          <span
            className="bg-raised px-2 py-1 rounded-md text-muted"
            title={clip.render_opts?.sport ? 'What the crowd and the whistle marked' : 'Scored as a gaming stream'}
          >
            {clip.render_opts?.sport ? 'match' : 'game'}{' '}
            <span className="text-ink font-semibold">{clip.scores.game}</span>
            {clip.scores.game_bonus ? <span className="text-accent"> +{clip.scores.game_bonus}</span> : null}
          </span>
        )}
        {clip.scores.sport_label && (
          <span className="bg-raised px-2 py-1 rounded-md text-ink" title={t("The match moment this clip is")}>
            {sportMoment(clip.scores)}
            {clip.scores.sport_bonus ? <span className="text-accent"> +{clip.scores.sport_bonus}</span> : null}
          </span>
        )}
      </div>
      {clip.scores.game_why && <p className="text-xs text-muted -mt-2">{clip.scores.game_why}</p>}
      {clip.scores.sport_why && (
        <p className="text-xs text-muted -mt-2" title={t("What marked this moment")}>
          {clip.scores.sport_why}
        </p>
      )}
      {clip.scores.plugin && (
        <p className="text-xs text-muted -mt-2" title={t("The Marketplace pipeline that found this moment, in its own words")}>
          Found by {clip.scores.plugin} {clip.scores.plugin_version}
          {clip.scores.plugin_label ? `: ${clip.scores.plugin_label}` : ''}
          {clip.scores.plugin_why ? ` · ${clip.scores.plugin_why}` : ''}
        </p>
      )}
      {/* Rate & understand (plugins/steps.py): each rating in the order it was
          applied (the last one counts), the score before any, and the notes. */}
      {(clip.scores.plugin_ratings ?? []).map((r, i) => (
        <p
          key={`rating-${i}`}
          className="text-xs text-muted -mt-2"
          title={t("A Marketplace plugin’s score for this moment, in its own words")}
        >
          Rated {r.score} by {r.name || r.plugin}
          {r.version ? ` ${r.version}` : ''}
          {r.reason ? ` · ${r.reason}` : ''}
        </p>
      ))}
      {clip.scores.found_score != null && (
        <p className="text-xs text-muted -mt-2" title={t("The score this moment had before any plugin rated it")}>
          Score when found: {clip.scores.found_score}
        </p>
      )}
      {pluginNotes(clip.scores.plugin_notes).map((n) => (
        <p
          key={n.key}
          className="text-xs text-muted -mt-2"
          title={t("What a Marketplace plugin said happens in this moment. Clips Kitty gives notes like this to the AI when it writes a new clip’s title, description and hashtags.")}
        >
          Notes from {n.who}: {n.texts.join(' · ')}
        </p>
      ))}
      {/* Suggest edits (plugins/steps.py suggest_edits): what each plugin
          suggested, and what came of it. They are used in the editor. */}
      {(clip.scores.plugin_edits ?? [])
        .filter((e) => e && typeof e.id === 'string' && e.edit)
        .map((e) => (
          <p
            key={`edit-${e.id}`}
            className="text-xs text-muted -mt-2"
            title={t("An edit a Marketplace plugin suggested for this clip. Using or hiding it in the editor comes in a later update.")}
          >
            {suggestionLine(e, { start: clip.start_s, end: clip.end_s })}
          </p>
        ))}
      {clip.scores.intent_why && (
        <p className="text-xs text-muted -mt-2" title={t("Points from the clip direction given with this video")}>
          Direction +{clip.scores.intent}: {clip.scores.intent_why}
          {clip.scores.required ? ` · kept as asked (${clip.scores.required})` : ''}
        </p>
      )}

      <div className="space-y-3">
        <div>
          <label className="label">Title</label>
          <input className="input mt-1" value={title} onChange={(e) => setTitle(e.target.value)} />
        </div>
        <div>
          <label className="label">Description</label>
          <textarea
            className="input mt-1 h-20 resize-none"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </div>
        <div>
          <label className="label">Hashtags (space-separated)</label>
          <input className="input mt-1" value={hashtags} onChange={(e) => setHashtags(e.target.value)} />
        </div>
        <div className="flex gap-3">
          <div className="flex-1">
            <label className="label">Start (s)</label>
            <input
              type="number"
              className="input mt-1"
              value={start}
              step={0.5}
              onChange={(e) => setStart(Number(e.target.value))}
            />
          </div>
          <div className="flex-1">
            <label className="label">End (s)</label>
            <input
              type="number"
              className="input mt-1"
              value={end}
              step={0.5}
              onChange={(e) => setEnd(Number(e.target.value))}
            />
          </div>
        </div>
      </div>

      <div className="flex gap-2 flex-wrap items-center">
        <button className="btn-accent" onClick={saveMetadata} disabled={busy !== null}>
          {busy === 'save' ? 'Saving…' : 'Save metadata'}
        </button>
        <button className="btn-ghost" onClick={rerender} disabled={busy !== null}>
          {busy === 'render' ? 'Queueing…' : 'Re-render'}
        </button>
        <input
          className="input !w-44"
          value={folder}
          onChange={(e) => {
            setFolder(e.target.value)
            setExportFolder(e.target.value)
          }}
          placeholder={t('export folder')}
          title={folder}
        />
        <button
          className="btn-ghost"
          onClick={async () => {
            const chosen = await pickExportFolder()
            if (chosen) setFolder(chosen)
          }}
          title={t('Choose where exported clips are saved')}
          aria-label={t('Choose export folder')}
        >
          <Folder />
        </button>
        <button className="btn-ghost" onClick={exportOne} disabled={busy !== null || exporting}>
          {busy === 'export' || exporting ? t('Exporting…') : t('Export')}
        </button>
        {/* Beside Export rather than only on the card in the grid: Export
            writes this one clip to a folder, and Publish is the same scope
            for the other destination. Always there (as the Editor page's
            Publish): with nothing set up, the window says how to connect one.
            Posting is not undoable, so it opens the confirm dialog rather
            than acting on the click, exactly like Publish all. */}
        {onPublish && (
          <button className="btn-ghost" onClick={onPublish} disabled={busy !== null}>
            {t('Publish ↗')}
          </button>
        )}
      </div>
      {exports && clipJobs.length > 0 && (
        <div ref={progressRow} className="space-y-2 scroll-mb-4">
          {/* One line per export, each keeping its place (and what a screen
              reader is told) from waiting to its result. */}
          {clipJobs.map((job) => (
            <ExportProgress key={jobKey(job)} jobs={[job]} onCancel={exports.cancel} />
          ))}
        </div>
      )}
      {notice && <p className="text-sm text-accent">{notice}</p>}
    </div>
  )
}
