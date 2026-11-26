import { useRef } from 'react'
import { openAISetup } from '../lib/aiSetup'
import {
  dropdownOf,
  pickerDropdowns,
  settingsProvider,
  shortName,
  type PickerDropdown,
  type PickerGroup,
  type PickerOption
} from '../lib/agentModels'
import { t } from '../lib/i18n'

/** The Ask Clips Kitty box's own model choice, as three dropdowns side by
 *  side: "Ollama" (this PC), "OpenRouter", and "Provider key" (only the
 *  providers with a key or a sign-in). The one holding the box's model shows
 *  that model, highlighted; the other two show just their names.
 *
 *  Choosing here changes only the box's model. The model that picks clips,
 *  the sidebar switcher and the Dashboard chip stay as they were set. */
export default function AssistantModelPicker({
  groups,
  value,
  loading,
  disabled,
  onChoose,
  onOpen
}: {
  groups: PickerGroup[]
  value: string
  loading: boolean
  disabled?: boolean
  onChoose: (spec: string) => void
  /** The list is read again when it is opened, so a key added in Settings
   *  shows up without restarting. */
  onOpen: () => void
}): JSX.Element {
  const dropdowns = pickerDropdowns(groups, value)
  // A model the list does not show (still loading, or no longer listed) is
  // still shown, in the dropdown it belongs to.
  const unlisted = value && !dropdowns.some((d) => d.chosen) ? dropdownOf(value) : null
  const opened = useRef(0)

  const option = (o: PickerOption): JSX.Element => (
    <option key={o.value} value={o.value} disabled={o.disabled} title={t(o.tooltip)}>
      {o.name ? `${o.name} · ${t(o.badge)}` : t(o.badge)}
    </option>
  )

  const one = (d: PickerDropdown): JSX.Element => {
    const holds = d.chosen || unlisted === d.id
    const empty = d.sections.length === 0
    return (
      <select
        key={d.id}
        className={`input !w-full min-w-0 !py-0.5 !px-1.5 text-[11px] truncate ${
          holds ? '!border-accent text-accent font-medium' : 'text-muted'
        }`}
        aria-label={`${t(d.name)}: ${t('model for this box')}`}
        title={`${t(d.tooltip)} ${t(
          'It only changes this box: your clips are still picked by the model chosen in the sidebar.'
        )}`}
        value={holds ? value : ''}
        disabled={disabled}
        onFocus={() => {
          // At most every 15 seconds: focus also fires on every click back in.
          if (Date.now() - opened.current > 15000) {
            opened.current = Date.now()
            onOpen()
          }
        }}
        onChange={(e) => {
          const picked = e.target.value
          if (!picked) return
          const provider = settingsProvider(picked)
          if (provider) {
            openAISetup(provider)
            return
          }
          onChoose(picked)
        }}
      >
        {holds ? (
          !d.chosen && <option value={value}>{shortName(value, groups)}</option>
        ) : (
          // What the closed dropdown shows: its own name.
          <option value="" disabled hidden>
            {t(d.name)}
          </option>
        )}
        {d.sections.map((section) =>
          section.label ? (
            <optgroup key={section.label} label={section.label}>
              {section.options.map(option)}
            </optgroup>
          ) : (
            section.options.map(option)
          )
        )}
        {empty && (
          <option value="loading" disabled>
            {loading ? t('Loading models…') : t('No models listed.')}
          </option>
        )}
      </select>
    )
  }

  return (
    <div className="grid grid-cols-3 gap-1 min-w-0" role="group" aria-label={t('Model for this box')}>
      {dropdowns.map(one)}
    </div>
  )
}
