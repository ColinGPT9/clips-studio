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
