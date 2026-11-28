import { t } from '../lib/i18n'
import { useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'
import type { Clip } from '../lib/types'
import { sportMoment } from '../lib/sports'
import { hasNewSuggestion } from '../lib/editSuggestions'
import ScoreBadge from './ScoreBadge'
import { AlertTriangle, Check, ExternalLink, Play, Sparkle, Star, Trash } from './icons'

const PROFILE_BADGE: Record<string, string> = {
  short_clips: '16:9',
  clips_140: '16:9',
  highlights: 'Highlights',
  edited_stream: 'Edited stream'
}

const PRESET_LABEL: Record<string, string> = {
  split: 'Split',
  split_fit: 'Split Fit',
  basecam: 'Basecam',
  half: 'Half',
  fullscreen: 'Fullscreen',
  blurred: 'Blurred',
  small_cam: 'Small Cam',
  circle_cam: 'Circle Cam',
  custom: 'Custom'
}

export default function ClipCard({
  clip,
  selected,
  checked,
  onToggleSelect,
  onClick,
  onDelete,
  onToggleExported,
  onPublish
}: {
  clip: Clip
  selected: boolean
  checked?: boolean
  onToggleSelect?: () => void
  onClick: () => void
  onDelete?: () => void
  onToggleExported?: () => void
  onPublish?: () => void
}): JSX.Element {
  const duration = Math.round(clip.end_s - clip.start_s)
  const name = clip.title || clip.hook || 'Untitled clip'
  const profile = clip.render_opts?.profile
  const formatTag = profile
    ? PROFILE_BADGE[profile] ?? '16:9'
    : clip.render_opts?.gaming
      ? PRESET_LABEL[clip.render_opts.gaming.used_preset ?? clip.render_opts.gaming.preset ?? ''] ?? 'Gaming'
      : null
  const exported = !!clip.exported_at
  const moment = sportMoment(clip.scores)
  const suggested = hasNewSuggestion(clip.scores?.plugin_edits)
  const safety = clip.scores?.safety
  const musicRisk = Boolean(safety?.music_copyright_risk)
  const goreWarn = Boolean(safety?.gore_safety_warning)

  // Lazy-load the thumbnail to avoid Chromium 6-connection pool starvation on 80+ clip lists.
  const boxRef = useRef<HTMLDivElement>(null)
  const [show, setShow] = useState(false)
  useEffect(() => {
    const el = boxRef.current
    if (!el || show) return
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setShow(true)
          io.disconnect()
        }
      },
      { rootMargin: '300px' }
    )
    io.observe(el)
    return () => io.disconnect()
  }, [show])

  return (
    <div className="relative group">
      <button
        onClick={onClick}
        aria-label={`${name}${moment ? `, ${moment}` : ''}, ${duration} seconds, score ${clip.score}${
          profile ? ', horizontal longform' : ', vertical Short'
        }${suggested ? ', suggested edit' : ''}${exported ? ', exported' : ''}${selected ? ', selected' : ''}`}
        aria-pressed={selected}
        className={`w-full text-left rounded-xl overflow-hidden bg-surface border transition-colors ${
          selected ? 'border-accent ring-1 ring-accent/30' : 'border-white/[0.07] hover:border-white/[0.16]'
        }`}
      >
        <div ref={boxRef} className="aspect-[9/16] bg-base relative">
          {show ? (
            <video
              src={api.mediaUrl(clip.id)}
              preload="metadata"
              muted
              className={`w-full h-full ${profile ? 'object-contain' : 'object-cover'}`}
            />
          ) : (
            <div className="w-full h-full bg-base flex items-center justify-center text-muted/30">
              <Play size={22} />
            </div>
          )}

          {onToggleSelect && (
            <button
              type="button"
              aria-label={checked ? 'Deselect clip' : 'Select clip'}
              onClick={(e) => {
                e.stopPropagation()
                onToggleSelect()
              }}
              className={`absolute top-2 left-2 z-20 size-5 rounded flex items-center justify-center transition-all ${
                checked
                  ? 'bg-accent text-base shadow ring-2 ring-accent/50'
                  : 'bg-black/60 hover:bg-black/85 text-white/60 border border-white/30'
              }`}
            >
              {checked ? <Check size={12} /> : null}
            </button>
          )}

          <span className="absolute bottom-2 right-2 bg-black/75 backdrop-blur-xs text-ink px-1.5 py-0.5 rounded text-[11px] font-medium tabular-nums">
            {duration}s
          </span>
        </div>

        <div className="p-2.5 space-y-2 border-t border-white/[0.06]">
          <p className="text-xs font-medium text-ink leading-snug line-clamp-2">{name}</p>

          <div className="flex items-center gap-1 flex-wrap text-[10px]">
            <ScoreBadge score={clip.score} />

            {duration >= 60 && (
              <span
                className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-success/15 text-success border border-success/25 font-semibold tabular-nums"
                title="Monetized: clip is 60s+ (TikTok Creator Rewards & YouTube monetization eligible)"
              >
                <Check size={10} /> 60s+
              </span>
            )}

            {formatTag && (
              <span className="px-1.5 py-0.5 rounded bg-raised text-muted border border-white/[0.06] font-medium">
                {formatTag}
              </span>
            )}

            {musicRisk && (
              <span
                className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-warn/15 text-warn border border-warn/25 font-medium"
                title="Copyright music risk detected"
              >
                <AlertTriangle size={10} /> Music
              </span>
            )}

            {goreWarn && (
              <span
                className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-error/15 text-error border border-error/25 font-medium"
                title={safety?.warning_range ? `Gore flag (${safety.warning_range})` : 'Visual gore flag'}
              >
                <AlertTriangle size={10} /> Gore
              </span>
            )}

            {suggested && (
              <span
                className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-accent/15 text-accent font-medium"
                title={t('A Marketplace plugin suggested an edit for this clip. Open it in the editor to see it.')}
              >
                <Sparkle size={10} /> Edit
              </span>
            )}
          </div>

          {moment && (
            <p className="text-[11px] text-accent truncate" title={clip.scores.sport_why}>
              {moment}
            </p>
          )}
        </div>
      </button>

      {onToggleExported && (
        <button
          aria-label={exported ? `Unstar ${name} (not exported)` : `Star ${name} as exported`}
          aria-pressed={exported}
          title={
            exported
              ? 'Exported. Click to unstar.'
              : 'Star as exported. Export all skips starred clips.'
          }
          onClick={(e) => {
            e.stopPropagation()
            onToggleExported()
          }}
          className={`absolute top-2 z-10 p-1.5 rounded-md bg-black/65 transition-all ${
            exported
              ? `text-amber-400 opacity-100 ${
                  onDelete ? 'right-2 group-hover:right-10 group-focus-within:right-10' : 'right-2'
                }`
              : `text-white/80 opacity-0 group-hover:opacity-100 focus:opacity-100 hover:text-amber-400 ${
                  onDelete ? 'right-10' : 'right-2'
                }`
          }`}
        >
          <Star className={exported ? 'fill-current' : ''} />
        </button>
      )}

      {onDelete && (
        <button
          aria-label={`Delete ${name}`}
          title={t('Delete this clip and its file. The video and other clips stay.')}
          onClick={(e) => {
            e.stopPropagation()
            if (
              window.confirm(
                `Delete this clip and its file?\n\n"${name}"\n\nOnly this clip is removed — the video and your other clips stay. Can't be undone.`
              )
            ) {
              onDelete()
            }
          }}
          className="absolute top-2 right-2 z-10 p-1.5 rounded-md bg-black/65 text-white/80 opacity-0 group-hover:opacity-100 focus:opacity-100 hover:bg-red-500 hover:text-white transition"
        >
          <Trash />
        </button>
      )}

      {onPublish && (
        <button
          aria-label={`Publish ${name}`}
          title={t('Publish just this clip')}
          onClick={(e) => {
            e.stopPropagation()
            onPublish()
          }}
          className="absolute bottom-[calc(2.5rem+2.25rem)] left-2 z-10 px-2 py-1 rounded-md bg-black/75 text-white/90 text-[10px] font-medium inline-flex items-center gap-1 opacity-0 group-hover:opacity-100 focus:opacity-100 hover:bg-accent hover:text-base transition"
        >
          Publish <ExternalLink size={10} />
        </button>
      )}
    </div>
  )
}
