import { useCallback, useEffect, useState } from 'react'
import { api, errorText } from '../lib/api'
import { t } from '../lib/i18n'
import type { GpuSpeech } from '../lib/types'

/** Is the download moving right now? */
export function speechDownloading(s: GpuSpeech | null): boolean {
  return !!s && (s.download.status === 'starting' || s.download.status === 'downloading')
}

function gb(bytes: number): string {
  return (bytes / 1e9).toFixed(2)
}

/** The download's size, or what is left of it after a cut or cancelled
 *  download (it carries on where it stopped): "1.95 GB" or "1.12 GB left". */
export function speechSize(info: GpuSpeech): string {
  const left = info.missing_bytes
  if (left > 0 && left < info.size_bytes && info.missing_text) {
    return t('{size} left').replace('{size}', () => info.missing_text)
  }
  return info.size_text
}

/** The speech model for AMD and Intel cards (Whisper on DirectML): what the
 *  engine says about it, asked again every second while it downloads. Null
 *  until the engine answers, and on an engine too old to know the route. */
export function useGpuSpeech(): [GpuSpeech | null, () => Promise<void>] {
  const [info, setInfo] = useState<GpuSpeech | null>(null)
  const refresh = useCallback(async () => {
    try {
      setInfo(await api.gpuSpeech())
    } catch {
      setInfo(null)
    }
  }, [])
  useEffect(() => {
    void refresh()
  }, [refresh])
  const moving = speechDownloading(info)
  useEffect(() => {
    if (!moving) return
    const id = window.setInterval(() => void refresh(), 1000)
    return () => window.clearInterval(id)
  }, [moving, refresh])
  return [info, refresh]
}

/** The Settings row (and the setup wizard's progress): speech-to-text runs
 *  on the processor until the person downloads the graphics-card model.
 *  Shown only where the engine offers it, so NVIDIA and CPU-only PCs never
 *  see it. Nothing downloads until Download is clicked. */
export default function GpuSpeechRow({
  info,
  refresh
}: {
  info: GpuSpeech | null
  refresh: () => Promise<void>
}): JSX.Element | null {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  if (!info || !info.offered) return null

  const d = info.download
  const moving = speechDownloading(info)
  const pct = d.total ? Math.min(100, Math.floor((d.completed * 100) / d.total)) : 0

  const download = async (): Promise<void> => {
    setBusy(true)
    setError('')
    try {
      await api.gpuSpeechDownload()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
      await refresh()
    }
  }
  const cancel = async (): Promise<void> => {
    setBusy(true)
    try {
      await api.gpuSpeechCancel()
    } finally {
      setBusy(false)
      await refresh()
    }
  }

  if (info.installed) {
    return (
      <div className="text-sm" aria-label={t('Speech-to-text model')}>
        <p className="font-medium">{t('Speech-to-text model')}</p>
        <p className="text-xs text-muted mt-0.5">
          {`✓ ${t('Speech-to-text runs on your graphics card:')} ${info.card}`}
        </p>
      </div>
    )
  }

  const stopped = d.status === 'error' || d.status === 'cancelled' ? d.error : null
  return (
    <div className="text-sm" aria-label={t('Speech-to-text model')}>
      <p className="font-medium">{t('Speech-to-text model')}</p>
      {info.card && (
        <p className="text-xs text-muted mt-0.5">{`${t('Your graphics card:')} ${info.card}`}</p>
      )}
      <p className="text-xs text-muted mt-0.5 leading-relaxed">
        {`${t('Speech-to-text runs on the processor until you download its graphics-card model')} (${info.size_text}). ${t('It is the same model NVIDIA cards use, and much faster.')}`}
      </p>
      {moving && (
        <div className="mt-2">
          <p className="text-xs text-muted tabular-nums">
            {`${t('Downloading')} · ${pct}% · ${gb(d.completed)} / ${gb(d.total)} ${t('GB')}`}
          </p>
          <div
            className="h-2 mt-1.5 rounded-full bg-raised overflow-hidden"
            role="progressbar"
            aria-label={t('Speech model download')}
            aria-valuenow={pct}
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <div
              className="h-full bg-accent rounded-full transition-[width] duration-500"
              style={{ width: `${Math.max(2, pct)}%` }}
            />
          </div>
        </div>
      )}
      {(stopped || error) && <p className="text-xs text-yellow-400 mt-1.5">{error || stopped}</p>}
      <div className="flex gap-2 mt-2">
        {moving ? (
          <button className="btn-ghost !py-1.5" disabled={busy} onClick={() => void cancel()}>
            {t('Cancel')}
          </button>
        ) : (
          <button className="btn-accent !py-1.5" disabled={busy} onClick={() => void download()}>
            {`${t('Download')} (${speechSize(info)})`}
          </button>
        )}
      </div>
    </div>
  )
}
