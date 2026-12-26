import { useEffect } from 'react'
import { api } from './api'
import { clipto, tellAccounts, tellSignedOut } from './clipto'
import { t } from './i18n'
import type { StudioEvent } from './types'
import { useEvents } from './useEvents'

/** Desktop notifications for a queue running unattended.
 *
 *  The whole reason the queue exists is that a batch takes hours and the user
 *  walks away, so this must be mounted at the app shell — not on the queue
 *  page, which is precisely the screen they will not be looking at.
 *
 *  Suppressed while the window is focused: a toast telling you what you are
 *  already watching is just noise. */

const FINISH_KEY = 'notify-on-finish'
const EMPTY_KEY = 'notify-on-queue-empty'

export function notifyOnFinish(): boolean {
  return localStorage.getItem(FINISH_KEY) !== 'false'
}

export function notifyOnQueueEmpty(): boolean {
  return localStorage.getItem(EMPTY_KEY) !== 'false'
}

export function setNotifyOnFinish(on: boolean): void {
  localStorage.setItem(FINISH_KEY, String(on))
}

export function setNotifyOnQueueEmpty(on: boolean): void {
  localStorage.setItem(EMPTY_KEY, String(on))
}

function send(title: string, body: string): void {
  if (document.hasFocus()) return
  void window.studio?.notify?.(title, body)
}

export function notifyApproval(itemId: number, joke: boolean): void {
  if (document.hasFocus()) return
  void window.studio?.notify?.('Clips Kitty', `Clip #${itemId} is waiting: Approve, Deny${joke ? ' or Damage Control' : ''}?`, 'clip-approval')
}

/** Clipto Mining's sign-in ran out, or an account has to be linked before
 *  links can go in: one Windows notification. Also looked at
 *  when the app starts, because the engine may have found out before this
 *  page listened. With every switch off, Clipto Mining is not asked. */
async function noticeSignedOut(): Promise<void> {
  const say = (title: string, body: string): void => void window.studio?.notify?.(title, body)
  const automation = await api.automation()
  if (automation.clipto !== true) return
  const status = await clipto.status()
  tellSignedOut(
    status,
    say,
    {
      content_rewards: t('Content Rewards signed you out. Sign in again to keep putting links in.'),
      vyro: t('Vyro signed you out. Sign in again to keep putting links in.')
    }
  )
  tellAccounts(status.accounts, say, (account) => t(`${account}, or your links there don't go in.`))
}

export function useQueueNotifications(): void {
  useEffect(() => {
    let id: ReturnType<typeof setTimeout>
    const look = (left: number): void => {
      id = setTimeout(() => void noticeSignedOut().catch(() => left > 0 && look(left - 1)), 10_000)
    }
    look(30) // the engine may take a while to start
    return () => clearTimeout(id)
  }, [])
  useEvents((e: StudioEvent) => {
    if (e.type === 'clipto') void noticeSignedOut().catch(() => undefined)
    if (e.type !== 'job') return
    // Re-renders and subtitle exports finish in seconds while the user is
    // sitting there; only a video worth walking away from is worth a toast.
    if (e.job_type && e.job_type !== 'process') return
    if (e.status !== 'done' && e.status !== 'failed') return

    const name = e.title || 'A video'
    const remaining = typeof e.remaining === 'number' ? e.remaining : null

    if (notifyOnFinish()) {
      if (e.status === 'failed') {
        send('Clips Kitty', `${name} failed — ${e.error || 'see the queue for details'}`)
      } else {
        const left =
          remaining === null
            ? ''
            : remaining === 0
              ? ''
              : ` ${remaining} ${remaining === 1 ? 'video' : 'videos'} remaining.`
        send('Clips Kitty', `${name} has finished processing.${left}`)
      }
    }

    // The batch is done. Sent separately from the per-video toast so turning
    // per-video notifications off still leaves the one that matters most.
    if (remaining === 0 && notifyOnQueueEmpty()) {
      send('Clips Kitty', 'All queued videos have finished processing.')
    }
  })
}
