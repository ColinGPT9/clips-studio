import { t } from '../../lib/i18n'

/** The most clips one video can be asked for: the engine's MAX_CLIPS_LIMIT
 *  (server/api.py), which holds any larger number to it. */
export const MAX_CLIPS_LIMIT = 50

/** The numbers offered. A number set elsewhere (AI Chat, MCP) that is not in
 *  the list is shown as well, so the choice never reads as Auto by mistake. */
const STEPS = [1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40, 50]

/** A saved or typed limit, held to 1-50; anything else is Auto (undefined). */
export function cleanMaxClips(value: unknown): number | undefined {
  const n = typeof value === 'number' ? value : Number(value)
  if (!Number.isFinite(n) || n < 1) return undefined
  return Math.min(MAX_CLIPS_LIMIT, Math.floor(n))
}

/** Whether a limit means anything for these options: not for one clip of the
 *  whole video, nor for Longform's Highlights and Edited Stream, which make
 *  one long video rather than separate clips. */
export function maxClipsApplies(o: {
  whole?: boolean
  longform?: { mode: string } | null
}): boolean {
  if (o.whole) return false
  const mode = o.longform?.mode
  return mode !== 'highlights' && mode !== 'edited_stream'
}

/** These options without a Max clips that would not be used: a hidden field
 *  never sends a number (Longform Highlights would otherwise be built from
 *  only that many moments). An undefined max_clips is dropped too. */
export function withoutUnusedMaxClips<
  T extends { whole?: boolean; longform?: { mode: string } | null; max_clips?: number }
>(o: T): T {
  if (o.max_clips !== undefined && maxClipsApplies(o)) return o
  if (!('max_clips' in o)) return o
  const { max_clips: _unused, ...rest } = o
  return rest as T
}

/** Max clips (#258): Auto keeps every clip that passes the quality bar, as
 *  always; a number keeps only that many, the highest-scoring, and the rest
 *  are never made, so the video is done sooner. */
export default function MaxClipsField({
  value,
  onChange,
  name
}: {
  value: number | undefined
  onChange: (value: number | undefined) => void
  /** Added to the field's name for screen readers, such as the video's number. */
  name?: string
}): JSX.Element {
  const current = cleanMaxClips(value)
  const steps = current !== undefined && !STEPS.includes(current) ? [...STEPS, current].sort((a, b) => a - b) : STEPS
  return (
    <label
      className="flex items-center gap-2 text-sm shrink-0 whitespace-nowrap"
      title={t(
        'Auto makes every clip that passes the quality bar. Pick a number to get at most that many: the highest-scoring clips are kept and the others are not made, so the video finishes sooner.'
      )}
    >
      {t('Max clips')}
      <select
        className="input !w-24"
        value={current === undefined ? '' : String(current)}
        onChange={(e) => onChange(cleanMaxClips(e.target.value === '' ? undefined : Number(e.target.value)))}
        aria-label={name ? `${t('Max clips')} ${name}` : t('Max clips')}
      >
        <option value="">{t('Auto')}</option>
        {steps.map((n) => (
          <option key={n} value={String(n)}>
            {n}
          </option>
        ))}
      </select>
    </label>
  )
}
