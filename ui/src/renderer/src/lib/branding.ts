import type { BrandingProfile } from './types'

/** Which branding profile a watermark comes from: one choice for the whole
 *  app, the profile picked last, kept in the page's own storage. */

const ENABLED_KEY = 'watermark-enabled'
const PROFILE_KEY = 'watermark-profile-id'

/** Whether branding is on + which profile is active (read by the Generate
 *  bar to attach watermark_profile_id to new jobs). */
export function watermarkSelection(): { enabled: boolean; profileId: number | null } {
  const id = Number(localStorage.getItem(PROFILE_KEY))
  return {
    enabled: localStorage.getItem(ENABLED_KEY) === 'true',
    profileId: id > 0 ? id : null
  }
}

export function setWatermarkEnabled(on: boolean): void {
  localStorage.setItem(ENABLED_KEY, String(on))
}

export function setWatermarkProfile(id: number | null): void {
  if (id) localStorage.setItem(PROFILE_KEY, String(id))
  else localStorage.removeItem(PROFILE_KEY)
}

/** The first of `wanted` that still exists, else the first profile there is
 *  (one made on the Creators page was never picked here). */
export function pickBranding(
  profiles: BrandingProfile[],
  ...wanted: (number | null | undefined)[]
): BrandingProfile | null {
  for (const id of wanted) {
    const one = profiles.find((p) => p.id === id)
    if (one) return one
  }
  return profiles[0] ?? null
}

/** A video's options once `id` is the active profile. Only a video with
 *  Watermark ticked changes. 0: ticked, and there is no profile yet, so it
 *  can't start before one is made. */
export function withBranding<T extends { watermark_profile_id?: number | null }>(options: T, id: number | null): T {
  return options.watermark_profile_id == null ? options : { ...options, watermark_profile_id: id ?? 0 }
}
