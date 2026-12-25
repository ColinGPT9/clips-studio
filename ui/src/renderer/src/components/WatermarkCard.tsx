import { t } from '../lib/i18n'
import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { pickBranding, setWatermarkProfile, watermarkSelection } from '../lib/branding'
import type { BrandingProfile, WatermarkConfig } from '../lib/types'
import WatermarkControls, { DEFAULT_WATERMARK } from './WatermarkControls'

/** Branding-profile management: create/switch/edit/save/delete the saved
 *  profiles. Shown in the Generate bar (below the Watermark toggle), so it
 *  matches the Caption-style and Longform expandable rows. The enable toggle
 *  itself lives in the Generate bar, and hears from here which profile is
 *  active (null: there is none). */
export default function BrandingEditor({ onActive }: { onActive: (id: number | null) => void }): JSX.Element {
  const [profiles, setProfiles] = useState<BrandingProfile[]>([])
  const [activeId, setActiveId] = useState<number | null>(watermarkSelection().profileId)
  const [name, setName] = useState('')
  const [config, setConfig] = useState<WatermarkConfig>(DEFAULT_WATERMARK)
  const [notice, setNotice] = useState('')

  const activate = (p: BrandingProfile): void => {
    setActiveId(p.id)
    setWatermarkProfile(p.id)
    setName(p.name)
    setConfig(p.config)
    onActive(p.id)
  }

  /** False: the engine didn't answer, which says nothing about the profiles. */
  const load = async (selectId?: number): Promise<boolean> => {
    const list = await api.branding().catch(() => null)
    if (!list) return false
    setProfiles(list)
    const pick = pickBranding(list, selectId ?? activeId)
    if (pick) {
      activate(pick)
      return true
    }
    setWatermarkProfile(null)
    onActive(null)
    return true
  }

  useEffect(() => {
    let open = true
    let timer: ReturnType<typeof setTimeout> | undefined
    const ask = async (): Promise<void> => {
      if (!(await load()) && open) timer = setTimeout(() => void ask(), 5000) // the engine is still starting
    }
    void ask()
    return () => {
      open = false
      if (timer) clearTimeout(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const flash = (m: string): void => {
    setNotice(m)
    setTimeout(() => setNotice(''), 3000)
  }

  const selectProfile = (id: number): void => {
    const p = profiles.find((x) => x.id === id)
    if (p) activate(p)
  }

  const save = async (): Promise<void> => {
    try {
      if (activeId) {
        await api.updateBranding(activeId, name || 'Branding', config)
        flash('Saved')
        await load(activeId)
      } else {
        const { id } = await api.createBranding(name || 'Branding', config)
        flash('Profile created')
        await load(id)
      }
    } catch (e) {
      flash(String(e))
    }
  }

  const newProfile = (): void => {
    setActiveId(null)
    setName('')
    setConfig(DEFAULT_WATERMARK)
  }

  const remove = async (): Promise<void> => {
    if (!activeId || !window.confirm(`Delete branding profile "${name}"?`)) return
    await api.deleteBranding(activeId)
    setActiveId(null)
    await load()
    if (profiles.length <= 1) newProfile()
  }

  return (
    <div className="w-full space-y-3 border-t border-raised/60 pt-3">
      <div className="flex items-center gap-2 flex-wrap">
        <p className="label shrink-0">Branding profile</p>
        <select
          className="input !w-48 !py-1 text-sm"
          value={activeId ?? ''}
          onChange={(e) => selectProfile(Number(e.target.value))}
        >
          {profiles.length === 0 && <option value="">(none yet)</option>}
          {profiles.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
        <button className="btn-ghost !py-1 text-xs" onClick={newProfile}>
          + New
        </button>
        {activeId && (
          <button className="text-xs text-muted hover:text-red-400" onClick={remove}>
            Delete
          </button>
        )}
        <input
          className="input !py-1 text-sm !w-52"
          value={name}
          placeholder={t("Profile name (e.g. YouTube Channel)")}
          onChange={(e) => setName(e.target.value)}
        />
      </div>

      <WatermarkControls config={config} onChange={(patch) => setConfig((c) => ({ ...c, ...patch }))} />

      <div className="flex items-center gap-3">
        <button className="btn-accent !py-1.5" onClick={save}>
          {activeId ? 'Save profile' : 'Create profile'}
        </button>
        {notice && <span className="text-xs text-accent">{notice}</span>}
        <span className="text-[11px] text-muted/70 ml-auto">
          Also settable per creator in the Creators tab.
        </span>
      </div>
    </div>
  )
}
