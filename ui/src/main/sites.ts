// The campaign sites Clipto Mining's background browser knows
// (./campaignBrowser.ts): their addresses, their words, and where their pages
// keep things. When a site changes its pages, this is the only file to change.
//
// Nothing here opens a page or presses anything. A page that does not look the
// way this file says is "changed": the browser then leaves it alone.

const OWN: ReadonlySet<string> = new Set(['127.0.0.1', 'localhost'])

/** A stand-in's address from the environment, for tests and the desktop test
 *  rounds. Only http on this computer is taken, so it can never point the
 *  browser anywhere else. */
export function loopback(raw: string | undefined): string {
  try {
    const url = new URL((raw ?? '').trim())
    return url.protocol === 'http:' && OWN.has(url.hostname) ? url.origin : ''
  } catch {
    return ''
  }
}

export interface Snapshot {
  title: string
  /** Every button on show: its whole text, and whether it can be pressed. */
  buttons: { text: string; enabled: boolean }[]
  /** Whether a "Sign in" link or button is on show. */
  signIn: boolean
  password: boolean
  /** Whether the page has drawn anything of its own yet. */
  drawn: boolean
  dialogs: number
}

export interface Site {
  /** What a campaign's id looks like. */
  id: RegExp
  /** Where a person signs in, when the site has one address for it. */
  login?: string
  /** The addresses the browser may be on. */
  origins: string[]
  /** A page every visitor may open, to see whether the person is signed in. */
  home: string
  campaign: (uuid: string) => string
  /** Whether `address` is exactly that campaign's page. */
  isCampaign: (address: string, uuid: string) => boolean
  isSignIn: (address: string) => boolean
  words: {
    join: string
    submit: string
    /** The label of the box a clip's link goes into. */
    link: RegExp
    /** The tick the site asks for beside it. */
    accept: RegExp
    signIn: string[]
  }
  /** The campaign's own data from a page's scripts, or null. */
  data: (scripts: string[], uuid: string) => Record<string, unknown> | null
}

export const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/

/** The site under `env` (process.env; tests pass their own). */
export function contentRewards(env: Record<string, string | undefined>): Site {
  const site = loopback(env.CLIPS_KITTY_TEST_CR_URL) || 'https://contentrewards.com'
  const id = loopback(env.CLIPS_KITTY_TEST_CR_ID_URL) || 'https://id.contentrewards.com'
  return {
    id: UUID,
    origins: [site, id],
    home: `${site}/c/discover`,
    campaign: (uuid) => `${site}/c/campaigns/${uuid}`,
    isCampaign: (address, uuid) => {
      const url = parsed(address)
      return !!url && url.origin === site && url.pathname.replace(/\/$/, '') === `/c/campaigns/${uuid}`
    },
    isSignIn: (address) => {
      const url = parsed(address)
      if (!url) return false
      // One stand-in can play both addresses.
      return url.origin === site ? /^\/login(\/|$)/.test(url.pathname) : url.origin === id
    },
    words: {
      join: 'Join Campaign',
      submit: 'Submit clip',
      link: /\blink\b/i,
      accept: /read the requirements/i,
      signIn: ['sign in', 'log in']
    },
    data: contentRewardsData
  }
}

function parsed(address: string): URL | null {
  try {
    return new URL(address)
  } catch {
    return null
  }
}

/** Whether the browser may be on `address`: one of the site's own addresses,
 *  with no name or password in it. */
export function onSite(site: Site, address: string): boolean {
  const url = parsed(address)
  return !!url && !url.username && !url.password && site.origins.includes(url.origin)
}

/** Whether a stand-in on this computer is in use (the test switches). */
export function usingStandIn(site: Site): boolean {
  return site.origins.every((origin) => loopback(origin) !== '')
}

// ---- a campaign page's data ---------------------------------------------------
//
// The page carries its data as text pieces in its scripts:
// self.__next_f.push([1,"<a JSON string>"]). Joined, they hold the campaign as
// JSON objects that start with {"banner". There are three on a page, each with
// some fields the others lack, so they are put together. In that format a text
// that starts with "$" is written "$$...", and one that starts with a single
// "$" is not a text but points at something else. "$ad" is a long text (a
// campaign's rules can be one), kept apart as "ad:T<its size>,<the text>".
// "$55:props:..." is a value one of the other two objects has; it is left out.

const PIECE = /self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)/g
const FIELDS_MAX = 200_000

function contentRewardsData(scripts: string[], uuid: string): Record<string, unknown> | null {
  let text = ''
  for (const script of scripts) {
    for (const piece of script.matchAll(PIECE)) {
      try {
        text += JSON.parse(piece[1]) as string
      } catch {
        // Not a piece of data after all.
      }
    }
  }
  let found: Record<string, unknown> | null = null
  try {
    for (let at = text.indexOf('{"banner"'); at >= 0; at = text.indexOf('{"banner"', at + 1)) {
      const one = objectAt(text, at)
      // Other campaigns ("More from ...") can be on the page too.
      if (one && one.id === uuid) found = Object.assign(found ?? {}, plain(one, text))
    }
  } catch {
    return null // A long text of it is missing: not the whole campaign.
  }
  if (!found) return null
  const metrics = found.metrics
  if (metrics && typeof metrics === 'object') found.metrics = { ...(metrics as object), chartPoints: undefined }
  return JSON.stringify(found).length <= FIELDS_MAX ? found : null
}

function plain(value: unknown, page: string): unknown {
  if (typeof value === 'string') {
    if (!value.startsWith('$')) return value
    if (value.startsWith('$$')) return value.slice(1)
    return /^\$[0-9a-f]+$/.test(value) ? longText(value.slice(1), page) : undefined
  }
  if (Array.isArray(value)) return value.map((v) => plain(v, page)).filter((v) => v !== undefined)
  if (!value || typeof value !== 'object') return value
  return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, plain(v, page)]).filter(([, v]) => v !== undefined))
}

function longText(id: string, page: string): string {
  const at = new RegExp(`(?<![0-9a-f])${id}:T([0-9a-f]+),`).exec(page) // not the end of a longer id
  if (!at) throw new Error('missing')
  // Its size is counted in bytes.
  const from = at.index + at[0].length
  const size = parseInt(at[1], 16)
  return Buffer.from(page.slice(from, from + size), 'utf8').subarray(0, size).toString('utf8')
}

/** The JSON object that starts at `at`, or null. */
function objectAt(text: string, at: number): Record<string, unknown> | null {
  let depth = 0
  let quoted = false
  for (let i = at; i < text.length; i++) {
    const c = text[i]
    if (quoted) {
      if (c === '\\') i++
      else if (c === '"') quoted = false
    } else if (c === '"') quoted = true
    else if (c === '{' || c === '[') depth++
    else if ((c === '}' || c === ']') && --depth === 0) {
      try {
        return JSON.parse(text.slice(at, i + 1)) as Record<string, unknown>
      } catch {
        return null
      }
    }
  }
  return null
}

/** Whether two names of a campaign are the same: spaces differ between the
 *  site's pages and lists. */
export function sameName(one: unknown, other: string): boolean {
  const even = (name: string): string => name.replace(/\s+/g, ' ').trim()
  return typeof one === 'string' && even(one) !== '' && even(one) === even(other)
}

/** Why a campaign's page can't be joined, read from its data and never from
 *  its button (a paused page says "Join Campaign" too), or '' when it can.
 *  A field that is missing means the page changed. */
export function notOpen(campaign: Record<string, unknown>): '' | 'changed' | 'ended' | 'invite' | 'apply' {
  const flags = ['requiresApplication', 'private', 'organizationPrivate'].map((key) => campaign[key])
  if (typeof campaign.status !== 'string' || flags.some((flag) => typeof flag !== 'boolean')) return 'changed'
  if (campaign.status !== 'active') return 'ended'
  if (campaign.private || campaign.organizationPrivate) return 'invite'
  return campaign.requiresApplication ? 'apply' : ''
}

// ---- robot checks -------------------------------------------------------------
//
// Seen: the browser stops at once and presses nothing. There is no way past
// one here and there never will be.

const CHECK_FRAMES = [
  /^https:\/\/challenges\.cloudflare\.com\//,
  /^https:\/\/([\w-]+\.)*hcaptcha\.com\//,
  /^https:\/\/([\w-]+\.)*(google\.com|recaptcha\.net)\/recaptcha\//,
  /^https:\/\/([\w-]+\.)*(arkoselabs|funcaptcha)\.com\//,
  /^https:\/\/([\w-]+\.)*captcha-delivery\.com\//
]
const CHECK_TITLES = /^(just a moment|attention required|verify(ing)? (that )?you are (a )?human|are you a robot|access denied|security check)\b/i

export function isCheckTitle(title: string): boolean {
  return CHECK_TITLES.test(title.trim())
}

/** Whether a frame on show is a robot check's. In a stand-in, a frame whose
 *  path starts with /robot-check plays one. */
export function isCheckFrame(address: string): boolean {
  if (loopback(address)) return parsed(address)?.pathname.startsWith('/robot-check') === true
  // reCAPTCHA's corner badge watches in silence and asks nothing.
  if (/[?&]size=invisible(&|$)/.test(address)) return false
  return CHECK_FRAMES.some((frame) => frame.test(address))
}

// ---- a page that changes --------------------------------------------------------

/** Whether a look at a page failed only because another came in its place. */
export function replaced(error: unknown): boolean {
  return error instanceof Error && /execution context|context with specified id|JSHandle|navigat|properties of null/i.test(error.message)
}

// ---- a post's link --------------------------------------------------------------

const POST_HOSTS = ['youtube.com', 'youtu.be', 'tiktok.com', 'instagram.com', 'x.com', 'twitter.com', 'facebook.com', 'fb.watch']

/** Whether `address` is a public post's link: the only thing ever typed into
 *  a page. */
export function isPostLink(address: string): boolean {
  const url = parsed(address)
  if (!url || url.protocol !== 'https:' || url.username || url.password || url.port || /\s/.test(address)) return false
  return address.length <= 500 && url.pathname.length > 1 &&
    POST_HOSTS.some((host) => url.hostname === host || url.hostname.endsWith(`.${host}`))
}
