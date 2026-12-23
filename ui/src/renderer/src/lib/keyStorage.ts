import { t } from './i18n'

/** Where a saved key is kept, in plain words, for the line under it in
 *  Settings (the engine's backend name, core/secrets.py backend_name). */
export function keyStoredText(storage: string): string {
  return storage === 'windows-dpapi'
    ? t('Stored safely on this PC, encrypted with your Windows account.')
    : t('Stored in a private file on this PC.')
}
