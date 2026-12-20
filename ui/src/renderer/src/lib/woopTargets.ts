import { platformLabel } from './uploadpost'

export interface WoopAccount {
  id: string
  platform: string
  username: string
}

/** Show the actual profiles, since a platform name does not identify a recipient. */
export function woopTargetLabel(platform: string, accounts: WoopAccount[] = []): string {
  const names = [...new Set(accounts.filter(account => account.platform === platform)
    .map(account => account.username.trim().replace(/^@/, '')).filter(Boolean))]
  return `${platformLabel(platform)}${names.length ? ` ${names.map(name => `@${name}`).join(', ')}` : ''}`
}

/** The account a platform posts to, from a choice kept from before. 'gone': the
 *  chosen account isn't connected any more. That is never read as "all": the
 *  person picks again before anything is posted. */
export function pickedAccount(platform: string, accounts: WoopAccount[], kept: unknown): string {
  if (typeof kept !== 'string' || !kept || kept === 'all') return 'all'
  return accounts.some((a) => a.platform === platform && a.id === kept) ? kept : 'gone'
}

/** A watched channel's "Post to" for one platform, from what it saved (an
 *  id, the exact ids, or nothing from an older version): the id, '' for
 *  every account connected, 'kept' for some of them (the names are shown),
 *  'gone' when none of them is connected any more, and 'pick' when it was
 *  saved before the accounts could be read and several are connected now. */
export function watchPick(platform: string, accounts: WoopAccount[], kept: unknown): string {
  const mine = accounts.filter((a) => a.platform === platform).map((a) => a.id)
  if (typeof kept === 'string') {
    if (!kept || kept === 'all') return ''
    return mine.includes(kept) ? kept : 'gone'
  }
  if (Array.isArray(kept)) {
    if (!kept.length) return mine.length > 1 ? 'pick' : ''
    const live = kept.filter((k) => mine.includes(String(k)))
    if (!live.length) return 'gone'
    if (live.length === 1 && kept.length === 1) return String(live[0])
    return live.length === mine.length && kept.length === mine.length ? '' : 'kept'
  }
  return ''
}

/** The ids a "Post to" choice names, from one id or several. */
export function keptIds(kept: unknown): string[] {
  if (typeof kept === 'string') return kept && kept !== 'all' ? [kept] : []
  return Array.isArray(kept) ? kept.map(String) : []
}
