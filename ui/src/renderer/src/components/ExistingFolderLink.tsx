// Setup's "I already have a Clips Kitty folder..." (#313). After reinstalling
// (a Store reinstall removes the app's own folder) the library may still be
// on another drive; this points Clips Kitty at it before Setup downloads
// gigabytes of models onto C: again. Copies nothing.
import { useState } from 'react'
import { api, errorText } from '../lib/api'
import { t } from '../lib/i18n'

export default function ExistingFolderLink(): JSX.Element | null {
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const storage = window.studio?.storage
  if (!storage) return null
  return (
    <div className="mt-4 text-xs">
      <button
        className="text-accent underline"
        disabled={busy}
        title={t('Use a Clips Kitty folder you already have, for example on another drive after reinstalling. Nothing is copied.')}
        onClick={async () => {
          setNote('')
          const picked = await storage.pickFolder('existing')
          if (!picked) return
          setBusy(true)
          try {
            const check = await api.storageCheck(picked)
            if (check.kind !== 'library') {
              setNote(
                check.kind === 'older_copy'
                  ? t('That is an older copy of your library. Pick another folder.')
                  : t('That folder has no Clips Kitty files.')
              )
              return
            }
            await api.storageUse(check.final)
            await storage.restart()
            window.location.reload()
          } catch (e) {
            setNote(errorText(e))
          } finally {
            setBusy(false)
          }
        }}
      >
        {t('I already have a Clips Kitty folder…')}
      </button>
      {note && <p className="text-muted mt-1">{note}</p>}
    </div>
  )
}
