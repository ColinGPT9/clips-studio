import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { t } from '../lib/i18n'
import { openStorageCard } from '../lib/storageLocation'
import type { GpuStats, SystemStats as Stats } from '../lib/types'

function fill(text: string, values: Record<string, string>): string {
  return text.replace(/\{(\w+)\}/g, (_m, k: string) => values[k] ?? '')
}

function gb(bytes: number): string {
  return `${(bytes / 1e9).toFixed(1)} GB`
}

function Widget({
  label,
  value,
  sub,
  title
}: {
  label: string
  value: string
  sub?: string
  title?: string
}): JSX.Element {
  return (
    <div className="card flex-1 min-w-36" title={title}>
      <p className="label">{label}</p>
      <p className="text-2xl font-bold mt-1">{value}</p>
      {sub && <p className="text-xs text-muted mt-0.5">{sub}</p>}
    </div>
  )
}

function Inline({ label, value, title }: { label: string; value: string; title?: string }): JSX.Element {
  return (
    <span className="whitespace-nowrap" title={title}>
      <span className="text-muted">{label}</span> <span className="font-semibold">{value}</span>
    </span>
  )
}

/** AMD and Intel cards are read from Windows' own adapter list and Task
 *  Manager's GPU counters (server: core/display_adapters.py). `live: false`
 *  means this Windows has no GPU counters, so only name and memory are known. */
function isLive(gpu: GpuStats): boolean {
  return gpu.live !== false
}

function gpuTip(gpu: GpuStats): string | undefined {
  if (gpu.vendor !== 'amd' && gpu.vendor !== 'intel') return undefined
  const base = t(
    'Clips Kitty can use this card to pick clips, follow people, tell who is talking and hear game sounds. Speech-to-text uses it too once its model is downloaded (Settings, under Setup). Not tested by the developer, who has no AMD or Intel card.'
  )
  return isLive(gpu) ? base : `${base} ${t('Windows did not give live use for this card, so only its memory is shown.')}`
}

const BUILT_IN_TIP = 'Graphics built into the processor. Clips Kitty runs on the processor here; OpenRouter is faster on this PC.'

export default function SystemStats({ compact = false }: { compact?: boolean }): JSX.Element {
  const [stats, setStats] = useState<Stats | null>(null)

  useEffect(() => {
    let alive = true
    const poll = async (): Promise<void> => {
      try {
        const s = await api.systemStats()
        if (alive) setStats(s)
      } catch {
        if (alive) setStats(null)
      }
    }
    poll()
    const id = setInterval(poll, 5000)
    return () => {
      alive = false
      clearInterval(id)
    }
  }, [])

  if (!stats) {
    return compact ? (
      <span className="text-muted text-sm">Connecting…</span>
    ) : (
      <div className="card text-muted">Connecting to backend…</div>
    )
  }

  const gpu = stats.gpu
  const builtIn = !gpu ? (stats.display_adapter ?? null) : null

  if (compact) {
    return (
      <div className="flex gap-4 items-center text-sm flex-wrap">
        <Inline label="CPU" value={`${Math.round(stats.cpu_percent)}%`} />
        <Inline label="RAM" value={`${Math.round(stats.ram_percent)}%`} />
        <Inline
          label="GPU"
          title={gpu ? gpuTip(gpu) : builtIn ? t(BUILT_IN_TIP) : undefined}
          value={
            gpu
              ? isLive(gpu)
                ? `${gpu.gpu_percent}% · ${gb(gpu.vram_used)}/${gb(gpu.vram_total)}`
                : `${gpu.name} · ${gb(gpu.vram_total)}`
              : builtIn
                ? `${t('Built-in graphics:')} ${builtIn.name}`
                : 'CPU-only'
          }
        />
        <button
          type="button"
          className="whitespace-nowrap hover:underline"
          title={t('Where Clips Kitty keeps its files. Running out of space? Move them to another drive in Settings.')}
          onClick={openStorageCard}
        >
          <span className="text-muted">{t('Storage')}</span>{' '}
          <span className="font-semibold">{`${gb(stats.data_dir_bytes)} (${fill(t('{free} free'), { free: gb(stats.disk_free_bytes) })})`}</span>
        </button>
      </div>
    )
  }

  return (
    <div className="flex gap-3 flex-wrap">
      <Widget label="CPU" value={`${Math.round(stats.cpu_percent)}%`} />
      <Widget label="RAM" value={`${Math.round(stats.ram_percent)}%`} />
      {gpu ? (
        isLive(gpu) ? (
          <Widget
            label="GPU"
            value={`${gpu.gpu_percent}%`}
            sub={`${gpu.name} · ${gb(gpu.vram_used)} / ${gb(gpu.vram_total)} VRAM`}
            title={gpuTip(gpu)}
          />
        ) : (
          <Widget label="GPU" value={gb(gpu.vram_total)} sub={gpu.name} title={gpuTip(gpu)} />
        )
      ) : builtIn ? (
        <Widget label="GPU" value="—" sub={`${t('Built-in graphics:')} ${builtIn.name}`} title={t(BUILT_IN_TIP)} />
      ) : (
        <Widget label="GPU" value="—" sub="CPU-only mode" />
      )}
      <button
        type="button"
        className="flex-1 min-w-36 text-left"
        title={t('Where Clips Kitty keeps its files. Running out of space? Move them to another drive in Settings.')}
        onClick={openStorageCard}
      >
        <Widget label="Storage" value={gb(stats.data_dir_bytes)} sub={fill(t('{free} free'), { free: gb(stats.disk_free_bytes) })} />
      </button>
    </div>
  )
}
