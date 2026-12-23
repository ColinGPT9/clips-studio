import { t } from '../lib/i18n'
import type { PreflightCheck } from '../lib/types'
import OpenRouterPrompt from './OpenRouterPrompt'

/** The setup check's memory line (core/preflight.py check_memory: this PC has
 *  less than 16 GB and its AI runs here), the same in setup and in Settings,
 *  with OpenRouter as the easy way. A warning, never a stop. */
export default function LowMemoryPrompt({
  check,
  onSetup,
  className
}: {
  check: PreflightCheck
  onSetup?: () => void
  className?: string
}): JSX.Element {
  return (
    <OpenRouterPrompt
      className={className}
      prominent
      title={t('This PC has {n} GB of memory, and Clips Kitty is made for 16 GB.').replace(
        '{n}',
        String(parseInt(check.detail, 10))
      )}
      body={t(
        'It can still work, but AI on this PC may be very slow or stop partway. The easy way is OpenRouter: the AI runs online, with your own key, billed by OpenRouter to your account.'
      )}
      onSetup={onSetup}
    />
  )
}
