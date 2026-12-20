import { useEffect, useRef, useState } from 'react'
import { openAISetup } from '../lib/aiSetup'
import {
  dropdownOf,
  providerChoices,
  providerOf,
  settingsProvider,
  shortName,
  sourceModels,
  sourcesFor,
  startProvider,
  startSource,
  type DropdownId,
  type PickerGroup,
  type PickerOption
} from '../lib/agentModels'
import { t } from '../lib/i18n'

/** AI Chat's own model choice, the way Settings → AI chooses one: first the
 *  source, then only that source's models. One compact row, like the model
 *  picker by VS Code's chat box:
 *
 *    [Ollama (this PC) ▾] [gemma4:e4b ▾]
 *    [Provider key ▾] [Anthropic Claude ▾] [claude-x ▾]
 *
 *  The source is "Ollama (this PC)", "OpenRouter" or "Provider key", and it
 *  starts on the source of the model in use. With Ollama chosen only Ollama
 *  models are listed; with OpenRouter only OpenRouter's; with Provider key,
 *  the providers with a key or a sign-in, then only that provider's models
 *  (one with no key opens Settings → AI, as Settings does). Someone with a
 *  local server set up in Advanced settings has "Local server" as well.
 *
 *  Changing the source never changes the model by itself: it only shows that
 *  source's list, and the model changes when one is picked from it. Choosing
 *  here changes only the box's model. The model that picks clips, the sidebar
 *  switcher and the Dashboard chip stay as they were set. */
export default function AssistantModelPicker({
  groups,
  value,
  loading,
  disabled,
  onChoose,
  onOpen,
  onUnpicked
}: {
  groups: PickerGroup[]
  value: string
  loading: boolean
  disabled?: boolean
  onChoose: (spec: string) => void
  /** The list is read again when it is opened, so a key added in Settings
   *  shows up without restarting. */
  onOpen: () => void
  /** True while the list shown is not the one the model in use is from, so
   *  the panel names an AI that would not answer: the box waits for a pick. */
  onUnpicked: (unpicked: boolean) => void
}): JSX.Element {
  // Where the list comes from. Starts on the model in use, and follows it
  // when the model changes (a pick, or the engine's answer at the start);
  // a change of source alone leaves the model as it is.
  const [source, setSource] = useState<DropdownId>(() => startSource(value))
  const [provider, setProvider] = useState(() => startProvider(groups, value))
  const shownFor = useRef(value)
  useEffect(() => {
    if (shownFor.current === value) return
    shownFor.current = value
    setSource(startSource(value))
    setProvider(startProvider(groups, value))
  }, [value, groups])
  // The provider list arrives after the model: start on the model's own
  // provider once it is listed, unless one was already chosen.
  useEffect(() => {
    if (!provider) setProvider(startProvider(groups, value))
  }, [groups, value, provider])

  const opened = useRef(0)
  const refresh = (): void => {
    // At most every 15 seconds: focus also fires on every click back in.
    if (Date.now() - opened.current > 15000) {
      opened.current = Date.now()
      onOpen()
    }
  }

  const list = sourceModels(groups, value, source, provider)
  const providers = source === 'provider' ? providerChoices(groups) : []
  // The model in use belongs to the source (and provider) shown, so the
  // dropdown shows it; a model the list does not show (still loading, or no
  // longer listed) is still shown there.
  const inSource =
    !!value &&
    dropdownOf(value) === source &&
    (source !== 'provider' || !provider || providerOf(value, groups) === provider)
  const holds = list.chosen || inSource
  const unpicked = !!value && !holds
  useEffect(() => onUnpicked(unpicked), [unpicked, onUnpicked])
  const empty = list.sections.length === 0
  const boxOnly = t('It only changes this box: your clips are still picked by the model chosen in the sidebar.')
  const sources = sourcesFor(groups, value)
  const sourceInfo = sources.find((s) => s.id === source) ?? sources[0]

  const fullName = (): string => {
    for (const section of list.sections) {
      const hit = section.options.find((o) => o.value === value)
      if (hit?.name) return hit.name
    }
    return shortName(value, groups) || value
  }
  const modelTip =
    holds && value
      ? `${fullName()}. ${t(sourceInfo.tooltip)} ${boxOnly}`
      : `${value ? `${t('In use:')} ${shortName(value, groups)}. ` : ''}${t('Pick a model from this list to use it.')} ${boxOnly}`

  const option = (o: PickerOption): JSX.Element => (
    <option key={o.value} value={o.value} disabled={o.disabled} title={t(o.tooltip)}>
      {o.name ? `${o.name} · ${t(o.badge)}` : t(o.badge)}
    </option>
  )

  const select = 'input !w-auto min-w-0 !py-0.5 !px-1.5 text-[11px] truncate'
  const providerShown = providers.some((c) => c.value === provider)

  return (
    <div className="flex items-center gap-1 min-w-0" role="group" aria-label={t('Model for this box')}>
      <select
        className={`${select} shrink-0 max-w-[8.5rem] text-muted`}
        data-picker-source
        aria-label={t('Where the model runs')}
        title={`${t(sourceInfo.tooltip)} ${t('Changing this only shows its models: the model in use stays until you pick one.')}`}
        value={source}
        disabled={disabled}
        onFocus={refresh}
        onChange={(e) => {
          // Only the list changes. The model in use stays until one is picked.
          setSource(e.target.value as DropdownId)
        }}
      >
        {sources.map((s) => (
          <option key={s.id} value={s.id} title={t(s.tooltip)}>
            {t(s.name)}
          </option>
        ))}
      </select>
      {source === 'provider' && providers.length > 0 && (
        <select
          className={`${select} flex-1 max-w-[9rem] text-muted`}
          aria-label={t('Provider')}
          title={t('The providers you added your own key for, or signed in to. One without a key opens Settings → AI.')}
          value={providerShown ? provider : ''}
          disabled={disabled}
          onFocus={refresh}
          onChange={(e) => {
            const picked = e.target.value
            const setup = settingsProvider(picked)
            if (setup) {
              openAISetup(setup)
              return
            }
            setProvider(picked)
          }}
        >
          {!providerShown && (
            <option value="" disabled hidden>
              {t('Provider')}
            </option>
          )}
          {providers.map((c) => (
            <option
              key={c.value}
              value={c.value}
              title={c.hasKey ? c.label : t('Opens Settings → AI, where you add your key or sign in.')}
            >
              {c.hasKey ? c.label : `${c.label} · ${t(c.badge)}`}
            </option>
          ))}
        </select>
      )}
      <select
        className={`${select} flex-[2] ${holds ? '!border-accent text-accent font-medium' : 'text-muted'}`}
        data-picker-model
        aria-label={`${t(sourceInfo.name)}: ${t('model for this box')}`}
        title={modelTip}
        value={holds ? value : ''}
        disabled={disabled}
        onFocus={refresh}
        onChange={(e) => {
          const picked = e.target.value
          if (!picked) return
          const setup = settingsProvider(picked)
          if (setup) {
            openAISetup(setup)
            return
          }
          onChoose(picked)
        }}
      >
        {holds ? (
          !list.chosen && <option value={value}>{shortName(value, groups)}</option>
        ) : (
          // What the closed dropdown shows while the model in use is from
          // another source: an invitation, not a model.
          <option value="" disabled hidden>
            {empty ? (loading ? t('Loading models…') : t('No models listed.')) : t('Choose a model')}
          </option>
        )}
        {list.sections.map((section) =>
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
    </div>
  )
}
