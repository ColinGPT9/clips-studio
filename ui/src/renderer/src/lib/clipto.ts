import { plainRequest, sessionHeaders } from './api'

/** Clipto Mining: the engine's /clipto routes (server/clipto_api.py). They all
 *  take the desktop app's session, and a refusal is a sentence to show as it
 *  is. A channel with the switch off asks nothing here until its fold opens. */

export type CliptoBrowser = 'chrome' | 'msedge'
export const BROWSER_NAME: Record<CliptoBrowser, string> = { chrome: 'Chrome', msedge: 'Edge' }

export type CliptoSiteId = 'content_rewards' | 'vyro'

/** One campaign site and whether the person is signed in there. */
export interface CliptoSite {
  id: CliptoSiteId
  name: string
  state: '' | 'ok' | 'ended'
  /** A sentence to show beside it, or ''. */
  note: string
}

/** The browser and the sign-in, the same for every channel. */
export interface CliptoStatus {
  /** The desktop app has said which browsers this PC has. */
  here: boolean
  browser: CliptoBrowser | ''
  /** The ones on this PC. */
  browsers: CliptoBrowser[]
  /** Why no switch can go on here, '' when nothing is in the way. */
  problem: string
  signin: { site: '' | 'ok' | 'ended'; api: '' | 'ok' | 'ended'; vyro?: 'ok' | 'ended' }
  sites: CliptoSite[]
  /** One site is enough. Content Rewards' needs both halves: the site in its
   *  browser, and the connection. */
  signed_in: boolean
  /** A sign-in there was has run out. */
  signed_out: boolean
  /** Why the last sign-in didn't take, '' when there is nothing to say. */
  said: string
  window_open: boolean
  /** The person closed that window, and the engine looks whether they are signed in. */
  checking: boolean
  /** What to link on a site before the links that wait can go in, a sentence each. */
  accounts: string[]
}

export interface CliptoEvent {
  at: number
  what: 'joined' | 'sends' | 'in' | 'unsure' | 'approved' | 'refused' | 'waits' | 'checks' | 'failed' | 'skipped' | 'normal' | 'ended'
  campaign: string
  /** The campaign's own page, '' when the line is about none. */
  address: string
  detail: string
  platform?: string
  url?: string
  title?: string
  /** When a link that waits for an account is tried again, in seconds. */
  again?: number
}

/** One channel's switch and what became of its videos. */
export interface CliptoView {
  on: boolean
  without: 'nothing' | 'normal'
  /** Campaigns the person added themselves; they go before all others. */
  links: { uuid: string; name: string; address: string }[]
  /** After it was turned off: what is still going out and in. */
  left: { posts: number; links: number }
  in: number
  /** Like the status', for this channel's links alone. */
  accounts: string[]
  /** Why this channel's switch can't go on, '' when it can. */
  cannot: string
  /** What it is doing, when it tries again (0: no time), and the campaign it is about. */
  doing: { text: string; at: number; campaign?: string; address?: string }
  happened: CliptoEvent[]
}

export interface CliptoCampaign {
  uuid: string
  name: string
  address: string
  platforms: string[]
  pool: boolean | null
  site: CliptoSiteId
  /** Why the app can't do it, '' when nothing is known against it. */
  reason: string
}

/** What came of picking a campaign: the channel it was kept for, or the one
 *  that has to be watched first (null: its page names none). */
export interface CliptoPicked {
  name: string
  watch_id?: number
  channel?: { platform: 'youtube' | 'twitch' | 'kick'; channel: string } | null
}

async function call<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  return plainRequest<T>(path, {
    method,
    headers: await sessionHeaders(),
    ...(body === undefined ? {} : { body: JSON.stringify(body) })
  })
}

export const clipto = {
  /** `wait`: seconds the desktop app may take to say which browsers there are,
   *  right after the box opened. `browser`: as it would be with that one,
   *  which is only picked so far. */
  status: (wait = 0, browser: CliptoStatus['browser'] = '') =>
    call<CliptoStatus>(`/clipto/status?wait=${wait}&browser=${browser}`),
  chooseBrowser: (browser: CliptoBrowser) => call<CliptoStatus>('/clipto/settings', 'PATCH', { browser }),
  tryBrowser: (browser: CliptoStatus['browser'] = '') =>
    call<{ problem: string }>('/clipto/try', 'POST', { browser: browser || null }),
  /** Another browser than the app's becomes the app's once the person is signed in in it. */
  signIn: (site: CliptoSiteId, browser: CliptoStatus['browser'] = '') =>
    call<CliptoStatus>('/clipto/sign-in', 'POST', { site, browser: browser || null }),
  view: (watchId: number) => call<CliptoView>(`/watches/${watchId}/clipto`),
  /** `agreed` only from the box that says what it does by itself. */
  set: (watchId: number, change: { on?: boolean; without?: CliptoView['without']; agreed?: boolean }) =>
    call<CliptoView>(`/watches/${watchId}/clipto`, 'PUT', change),
  stopThese: (watchId: number) => call<CliptoView>(`/watches/${watchId}/clipto/stop`, 'POST'),
  forget: (watchId: number, campaign: string) =>
    call<CliptoView>(`/watches/${watchId}/clipto/forget`, 'POST', { campaign }),
  campaigns: (typed: string) =>
    call<{ campaigns: CliptoCampaign[]; problem: string; more: string }>(`/clipto/campaigns?q=${encodeURIComponent(typed)}`),
  pick: (campaign: string, watchId?: number) =>
    call<CliptoPicked>('/clipto/campaigns/add', 'POST', { campaign, watch_id: watchId ?? null })
}

let showing = 0

/** The box or a fold is open: the desktop app then says which browsers there
 *  are and can open the sign-in window, also while nothing is watched. Call
 *  what it gives back once, when it closes. */
export function needBrowser(): () => void {
  if (++showing === 1) void window.studio?.campaignBox?.(true)
  return () => {
    if (--showing === 0) void window.studio?.campaignBox?.(false)
  }
}

/** The desktop app hasn't said yet what this PC has, which takes a moment on
 *  a busy one. Never outside the desktop app: there it won't. */
export const looking = (status: CliptoStatus): boolean => !status.here && Boolean(window.studio?.campaignBox)

/** The channel in a link somebody pasted, by the site it is on; null when it
 *  isn't one Clips Kitty watches. The engine reads the rest. */
export function channelLink(text: string): { platform: 'youtube' | 'twitch' | 'kick'; channel: string } | null {
  const host = /^(?:https?:\/\/)?(?:www\.|m\.)?(youtube\.com|twitch\.tv|kick\.com)\/\S+/i.exec(text.trim())?.[1]?.toLowerCase()
  if (!host) return null
  return { platform: host === 'youtube.com' ? 'youtube' : host === 'twitch.tv' ? 'twitch' : 'kick', channel: text.trim() }
}

const TOLD: Record<CliptoSiteId, string> = { content_rewards: 'clipto-signed-out-told', vyro: 'clipto-signed-out-told-vyro' }

/** One Windows notification each time a site's sign-in runs out, however
 *  often the engine says so and whichever page is open. */
export function tellSignedOut(status: Pick<CliptoStatus, 'sites'>, say: (title: string, body: string) => void, texts: Record<CliptoSiteId, string>): void {
  for (const { id, state } of status.sites) {
    if (state !== 'ended') localStorage.removeItem(TOLD[id])
    else if (!localStorage.getItem(TOLD[id])) {
      localStorage.setItem(TOLD[id], '1')
      say('Clips Kitty', texts[id])
    }
  }
}

const ACCOUNTS_TOLD = 'clipto-accounts-told'
const TELL_AGAIN_MS = 7 * 86_400_000

/** One Windows notification for each account that has to be linked on a site.
 *  The engine says it again at every try, so what was told is kept for a week. */
export function tellAccounts(accounts: string[], say: (title: string, body: string) => void, text: (account: string) => string, now = Date.now()): void {
  const told = JSON.parse(localStorage.getItem(ACCOUNTS_TOLD) ?? '{}') as Record<string, number>
  const fresh = accounts.filter((a) => !(now - told[a] < TELL_AGAIN_MS))
  if (fresh.length === 0) return
  for (const a of fresh) {
    told[a] = now
    say('Clips Kitty', text(a))
  }
  localStorage.setItem(ACCOUNTS_TOLD, JSON.stringify(told))
}
