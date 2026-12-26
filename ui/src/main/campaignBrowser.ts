// Clipto Mining's background browser.
//
// The engine decides (server/clipto.py) and asks for one thing at a time over
// a long poll (server/clipto_bridge.py): is the person signed in, read this
// campaign's page, join it, put this link in. This file does it in the Chrome
// or Edge that is on the PC, with Playwright, and answers with what it saw.
//
// - Off, it does nothing: while no channel has Clipto Mining on and its
//   switch-on box is closed, it only asks this PC's own engine once a minute,
//   and Playwright is not loaded.
// - It has a profile of its own (<userData>/campaign-browser/<browser>/), so
//   the person's own browser, tabs and saved things are never touched. The
//   folder holds sign-ins: it stays out of logs, reports and feedback.
// - It runs without a window, so it can never come to the front or take the
//   keyboard, and it says openly that it is automated.
// - Signing in is the person's: a plain window of the same browser and
//   profile, with nothing automated in it. The two never run together.
// - It stays on the site's own addresses (./sites.ts). A page that does not
//   look the way it should, a password box or a robot check: nothing is
//   pressed, and the engine is told why.
// - It presses "Join Campaign" and "Submit clip", and types only a post's
//   link. The engine names a campaign by its id; the address is made here.
// - A job names its site. Vyro's pages are ./vyro.ts's, with their own few
//   buttons; there a form may also be given the clip's own file.
import { execFile, spawn } from 'node:child_process'
import { closeSync, existsSync, mkdirSync, openSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { join, win32 } from 'node:path'
import { app, ipcMain, type WebContents } from 'electron'
import type { BrowserContext, ElementHandle, Page, Response } from 'playwright-core'
import {
  contentRewards,
  isCheckFrame,
  isCheckTitle,
  isPostLink,
  notOpen,
  onSite,
  replaced,
  sameName,
  usingStandIn,
  type Site,
  type Snapshot
} from './sites'
import { Vyro, vyro, type Hands } from './vyro'

export type Browser = 'chrome' | 'msedge'
export const BROWSERS: readonly Browser[] = ['chrome', 'msedge']

/** Why a job was not done. "changed" is every page that does not look the way
 *  ./sites.ts says. */
export type Reason =
  | 'signed_out' | 'robot_check' | 'changed' | 'gone' | 'ended' | 'region' | 'apply' | 'invite' | 'offline' | 'timeout'
  | 'no_browser' | 'blocked' | 'signin_open' | 'crashed' | 'not_allowed'

export class Stop extends Error {
  reason: Reason
  constructor(reason: Reason) {
    super(reason)
    this.reason = reason
  }
}

export interface Job {
  job: string
  name: string
  browser?: unknown
  args?: Record<string, unknown>
  limit_s?: number
}
export type Answer = { ok: true; result: Record<string, unknown> } | { ok: false; error: Reason }

/** The longest each job may take, in seconds; `<job>_<site>` where one site
 *  needs its own. */
export const LIMITS: Readonly<Record<string, number>> = {
  try: 40,
  sign_in: 60,
  check_sign_in: 75,
  read: 75,
  join: 90,
  submit_page: 90,
  submit_page_vyro: 240,
  links: 75
}

/** 'none': without a window. 'minimised' is the second choice, for a site that
 *  turns out to refuse a browser without one: its window shows for a moment. */
const WINDOW: 'none' | 'minimised' = 'none'
// Edge puts the PC's Microsoft account into every new profile by itself, unless
// it is started with this off.
const EDGE_SIGN_IN = 'msImplicitSignin'
// A browser takes only the last list of features to turn off, so for Edge this
// one stands in for Playwright's own and names the ones of it that matter here.
const EDGE_OFF = [EDGE_SIGN_IN, 'msForceBrowserSignIn', 'AvoidCorsURLLoaderRestartOnRedirect', 'ThirdPartyStoragePartitioning',
  'HttpsFirstBalancedModeAutoEnable', 'HttpsUpgrades', 'MediaRouter', 'OptimizationHints', 'PaintHolding', 'Translate']
const IDLE_MS = 2 * 60_000
/** How long a page may take to show what it has for this person. */
const SETTLE_MS = 12_000
const UNCLEAR_KEEP = 10
const UNCLEAR_MS = 7 * 24 * 60 * 60_000
const LINES_MAX = 600
const LINE_CHARS = 600

/** A clip on this PC: the only kind of file a page is ever given. */
const isClip = (path: string): boolean =>
  /^[A-Za-z]:[\\/][^:*?"<>|]+\.mp4$/i.test(path) && !/[\\/]\.\.?[\\/]/.test(path) && statSync(path, { throwIfNoEntry: false })?.isFile() === true

const sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms))

// ---- which browsers this PC has --------------------------------------------------

const EXES: Readonly<Record<Browser, string>> = {
  chrome: 'Google\\Chrome\\Application\\chrome.exe',
  msedge: 'Microsoft\\Edge\\Application\\msedge.exe'
}
const POLICIES: Readonly<Record<Browser, string>> = {
  chrome: 'SOFTWARE\\Policies\\Google\\Chrome',
  msedge: 'SOFTWARE\\Policies\\Microsoft\\Edge'
}
const HTTPS_CHOICE = 'HKCU\\Software\\Microsoft\\Windows\\Shell\\Associations\\UrlAssociations\\https'

/** One registry key's own values, by name; {} when there is no such key. */
export type Registry = (key: string) => Promise<Record<string, string>>

export const readRegistry: Registry = (key) =>
  new Promise((resolve) => {
    if (process.platform !== 'win32') return resolve({})
    const reg = win32.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'reg.exe')
    execFile(reg, ['query', key], { windowsHide: true, timeout: 15_000 }, (error, out) =>
      resolve(error ? {} : registryValues(String(out)))
    )
  })

/** `reg query`'s output as values: "    Name    REG_SZ    value" lines. The
 *  key's own unnamed value is written "(Default)", in the PC's language. */
export function registryValues(out: string): Record<string, string> {
  const found: Record<string, string> = {}
  for (const line of out.split(/\r?\n/)) {
    const m = /^ {4}(.+?) {4}REG_\w+ {4}(.*)$/.exec(line)
    if (m) found[m[1].startsWith('(') ? '' : m[1]] = m[2].trim()
  }
  return found
}

/** Whether a PC's rules for this browser stop it from being used. A set
 *  UserDataDir matters most: our own profile folder would be ignored, and the
 *  browser could open the person's own. */
export function blockedBy(rules: Record<string, string>): boolean {
  const is = (name: string, value: number): boolean => name in rules && Number(rules[name]) === value
  return is('RemoteDebuggingAllowed', 0) || is('DeveloperToolsAvailability', 2) || is('HeadlessMode', 2) ||
    is('HeadlessModeEnabled', 0) || 'UserDataDir' in rules
}

/** The person's normal browser from Windows' own choice for https. */
export function normalOf(progId: string): Browser | '' {
  if (progId.startsWith('ChromeHTML')) return 'chrome'
  return progId.startsWith('MSEdgeHTM') ? 'msedge' : ''
}

/** Whether a running browser holds this profile. Chrome and Edge keep
 *  `lockfile` open for as long as they run and Windows removes it after them,
 *  so this also sees a window left open by the last start of the app. */
export function inUse(profile: string): boolean {
  const lock = join(profile, 'lockfile')
  if (!existsSync(lock)) return false
  try {
    closeSync(openSync(lock, 'r+'))
    return false // Nobody holds it: left behind by a power cut.
  } catch {
    return existsSync(lock)
  }
}

export interface View {
  installed: Record<Browser, boolean>
  normal: Browser | ''
  blocked: Record<Browser, boolean>
  signin_open: boolean
}

// ---- reading a page (these two run inside the page) -------------------------------

function lookAt(signInWords: string[]): Snapshot {
  const shown = (el: Element): boolean => {
    const r = el.getBoundingClientRect()
    return r.width > 0 && r.height > 0 && el.checkVisibility({ visibilityProperty: true, opacityProperty: true })
  }
  const words = (el: Element): string => (el as HTMLElement).innerText.replace(/\s+/g, ' ').trim()
  const buttons = [...document.querySelectorAll('button')].filter(shown)
  const links = [...document.querySelectorAll('a')].filter(shown)
  return {
    title: document.title,
    buttons: buttons.slice(0, 80).map((b) => ({
      text: words(b).slice(0, 80),
      enabled: !b.disabled && b.getAttribute('aria-disabled') !== 'true'
    })),
    signIn: [...links, ...buttons].some((el) => signInWords.includes(words(el).toLowerCase())),
    password: !!document.querySelector('input[type="password"]'),
    drawn: (document.body?.innerText ?? '').trim().length > 20,
    dialogs: [...document.querySelectorAll('[role="dialog"], [role="alertdialog"], dialog[open]')].filter(shown).length
  }
}

function firstButton(within: Element, word: string): Element | null {
  return [...within.querySelectorAll('button')].find((b) => {
    const r = b.getBoundingClientRect()
    return b.innerText.replace(/\s+/g, ' ').trim().toLowerCase() === word.toLowerCase() && r.width > 0 && r.height > 0 &&
      b.checkVisibility({ visibilityProperty: true, opacityProperty: true }) &&
      !b.disabled && b.getAttribute('aria-disabled') !== 'true'
  }) ?? null
}

// ---- the browser --------------------------------------------------------------------

export interface CampaignBrowserDeps {
  /** <userData>/campaign-browser */
  folder: string
  env?: Record<string, string | undefined>
  registry?: Registry
  idleMs?: number
  settleMs?: number
  window?: 'none' | 'minimised'
}

export class CampaignBrowser {
  private readonly deps: CampaignBrowserDeps
  private readonly env: Record<string, string | undefined>
  private readonly sites: ReadonlyMap<unknown, Site>
  /** The site of the job in hand: the browser stays on its addresses. */
  private site: Site
  /** The host a page tried to go to instead, for the kept words. */
  private strayed = ''
  private readonly registry: Registry
  private context: BrowserContext | null = null
  private running: Browser | null = null
  private page: Page | null = null
  private wandered = false
  /** True from a job's end or limit on: whatever is left of it stops. */
  private over = true
  private quitting = false
  private idle: ReturnType<typeof setTimeout> | null = null
  private known: { at: number; exes: Record<Browser, string>; normal: Browser | ''; blocked: Record<Browser, boolean> } | null = null

  constructor(deps: CampaignBrowserDeps) {
    this.deps = deps
    this.env = deps.env ?? process.env
    this.site = contentRewards(this.env)
    this.sites = new Map([['content_rewards', this.site], ['vyro', vyro(this.env)]])
    this.registry = deps.registry ?? readRegistry
  }

  profile(browser: Browser): string {
    return join(this.deps.folder, browser)
  }

  /** What this PC has, for the engine's page. The registry is read again at
   *  most every five minutes. */
  async view(): Promise<View> {
    const { exes, normal, blocked } = await this.look()
    return {
      installed: { chrome: !!exes.chrome, msedge: !!exes.msedge },
      normal,
      blocked,
      signin_open: this.signInOpen()
    }
  }

  /** All keys at once: on a busy PC each one takes a second or more, and the
   *  engine hears nothing of this app before they are read. */
  private async look(): Promise<NonNullable<typeof this.known>> {
    if (this.known && Date.now() - this.known.at < 5 * 60_000) return this.known
    const choice = Promise.all([`${HTTPS_CHOICE}\\UserChoiceLatest\\ProgId`, `${HTTPS_CHOICE}\\UserChoice`].map(this.registry))
    const exes = { chrome: '', msedge: '' }
    const blocked = { chrome: false, msedge: false }
    await Promise.all(BROWSERS.map(async (browser) => {
      const places = ['LOCALAPPDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)']
        .map((name) => this.env[name])
        .filter((base): base is string => !!base)
        .map((base) => win32.join(base, EXES[browser]))
      const roots = ['HKLM', 'HKCU']
      const appPaths = `SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\${win32.basename(EXES[browser])}`
      const [named, rules] = await Promise.all([appPaths, POLICIES[browser]].map((key) =>
        Promise.all(roots.map((root) => this.registry(`${root}\\${key}`)))))
      for (const { '': path } of named) if (path) places.push(path.replace(/^"|"$/g, ''))
      blocked[browser] = rules.some(blockedBy)
      exes[browser] = places.find((path) => existsSync(path)) ?? ''
    }))
    const chosen = (await choice).map((values) => values.ProgId).find(Boolean) ?? ''
    this.known = { at: Date.now(), exes, normal: normalOf(chosen), blocked }
    return this.known
  }

  /** Whether a sign-in window is open: a browser that is not ours holds one
   *  of our profiles. */
  signInOpen(): boolean {
    return BROWSERS.some((browser) => browser !== this.running && inUse(this.profile(browser)))
  }

  async run(job: Job): Promise<Answer> {
    if (this.quitting) return { ok: false, error: 'crashed' }
    if (this.idle) clearTimeout(this.idle)
    const name = job.args?.site ?? 'content_rewards'
    const site = this.sites.get(name)
    if (!site) return { ok: false, error: 'not_allowed' }
    this.site = site
    const limit = Math.min(Number(job.limit_s) || Infinity, LIMITS[`${job.name}_${String(name)}`] ?? LIMITS[job.name] ?? 0) * 1000
    this.over = false
    this.wandered = false
    this.strayed = ''
    const work = this.work(job)
    let timer: ReturnType<typeof setTimeout> | undefined
    const late = new Promise<never>((_resolve, reject) => {
      timer = setTimeout(() => reject(new Stop('timeout')), limit)
    })
    try {
      return { ok: true, result: await Promise.race([work, late]) }
    } catch (error) {
      const reason = this.reasonOf(error)
      if (reason === 'changed') await this.keepPicture(job.name)
      return { ok: false, error: reason }
    } finally {
      clearTimeout(timer)
      this.over = true
      // Closing the page ends whatever a late job still had in hand, so it
      // can't press anything after its answer.
      await this.page?.close().catch(() => undefined)
      this.page = null
      await Promise.race([work.catch(() => undefined), sleep(20_000)])
      this.idle = setTimeout(() => void this.close(), this.deps.idleMs ?? IDLE_MS)
      this.idle.unref?.()
    }
  }

  private async work(job: Job): Promise<Record<string, unknown>> {
    const args = job.args ?? {}
    const browser = BROWSERS.find((b) => b === job.browser)
    if (!browser) throw new Stop('not_allowed')
    if (job.name === 'try') return this.tryOut(browser)
    if (job.name === 'sign_in') return this.signIn(browser, this.site.login ?? String(args.address ?? ''))
    if (args.site === 'vyro') return this.vyro(browser, job.name, args)
    if (job.name === 'check_sign_in') {
      const seen = await this.open(browser, this.site.home)
      return { signed_in: !seen.signIn && !seen.password && !this.site.isSignIn(this.page!.url()) }
    }
    const uuid = String(args.uuid ?? '')
    if (!this.site.id.test(uuid)) throw new Stop('not_allowed')
    if (job.name === 'read') return this.read(browser, uuid)
    if (job.name === 'join') return this.join(browser, uuid, String(args.name ?? ''))
    if (job.name === 'submit_page') return this.submit(browser, uuid, String(args.name ?? ''), String(args.url ?? ''))
    throw new Stop('not_allowed')
  }

  /** Vyro's jobs: ./vyro.ts does them on a page of this browser's. */
  private async vyro(browser: Browser, job: string, args: Record<string, unknown>): Promise<Record<string, unknown>> {
    const said = (name: string): string => String(args[name] ?? '')
    const hands: Hands = {
      page: () => this.page!,
      site: this.site,
      open: (address) => this.open(browser, address),
      again: async () => this.settle(await this.load()),
      look: () => this.snapshot(),
      keep: () => this.keepPicture(job),
      stop: (why) => new Stop(why),
      settleMs: this.deps.settleMs ?? SETTLE_MS
    }
    const site = new Vyro(hands)
    if (job === 'check_sign_in') return site.signedIn()
    const [id, name, file] = [said('uuid'), said('name'), said('file')]
    if (!this.site.id.test(id) || !name.trim()) throw new Stop('not_allowed')
    if (job === 'read') return site.read(id, name)
    if (job === 'join') return site.join(id, name)
    if (job === 'links') return site.links(id, name)
    if (job !== 'submit_page' || (file && !isClip(file))) throw new Stop('not_allowed')
    return site.submit(id, name, { url: said('url'), platform: said('platform'), account: said('account'), file })
  }

  private reasonOf(error: unknown): Reason {
    if (error instanceof Stop) return error.reason
    if (this.wandered) return 'changed'
    const words = error instanceof Error ? error.message : ''
    if (!this.context || /crashed/i.test(words)) return 'crashed'
    if (/net::ERR_(?!ABORTED|BLOCKED|FAILED|TOO_MANY|INVALID|UNSAFE|UNKNOWN)/.test(words)) return 'offline'
    return 'changed'
  }

  // ---- starting and closing ----------------------------------------------------------

  private testArgs(): string[] {
    // Only together with stand-ins on this computer, for every site.
    if (![...this.sites.values()].every(usingStandIn)) return []
    try {
      const args = JSON.parse(this.env.CLIPS_KITTY_TEST_BROWSER_ARGS || '[]') as unknown
      return Array.isArray(args) ? args.filter((a): a is string => typeof a === 'string' && a.startsWith('--')) : []
    } catch {
      return []
    }
  }

  /** The environment a browser gets: never the app's own secrets. */
  private childEnv(): Record<string, string> {
    const env: Record<string, string> = {}
    for (const [name, value] of Object.entries(process.env)) {
      if (value !== undefined && !/^(CLIPS|ELECTRON_|NODE_OPTIONS|PLAYWRIGHT_)/i.test(name)) env[name] = value
    }
    return env
  }

  private async exeOf(browser: Browser): Promise<string> {
    const { exes, blocked } = await this.look()
    if (!exes[browser] || !existsSync(exes[browser])) {
      this.known = null // Looked for again next time: it may be installed by then.
      throw new Stop('no_browser')
    }
    if (blocked[browser]) throw new Stop('blocked')
    return exes[browser]
  }

  private async launch(browser: Browser, profile: string): Promise<BrowserContext> {
    const exe = await this.exeOf(browser)
    mkdirSync(profile, { recursive: true })
    const minimised = (this.deps.window ?? WINDOW) === 'minimised'
    const { chromium } = await import('playwright-core')
    const context = await chromium.launchPersistentContext(profile, {
      channel: browser,
      executablePath: exe,
      headless: !minimised,
      chromiumSandbox: true,
      serviceWorkers: 'block',
      acceptDownloads: false,
      permissions: [],
      viewport: minimised ? null : { width: 1280, height: 900 },
      env: this.childEnv(),
      args: [
        ...(minimised ? ['--mute-audio'] : []),
        ...(browser === 'msedge' ? [`--disable-features=${EDGE_OFF.join(',')}`] : []),
        ...this.testArgs()
      ],
      handleSIGINT: false,
      handleSIGTERM: false,
      handleSIGHUP: false,
      // The first start after the PC was turned on can take this long.
      timeout: 30_000
    })
    // A rule this PC gets from its company can send the browser to another
    // folder without a trace in the registry. Then it is not ours to use.
    if (!inUse(profile)) {
      await context.close().catch(() => undefined)
      throw new Stop('blocked')
    }
    if (minimised) {
      const session = await context.newCDPSession(context.pages()[0] ?? (await context.newPage()))
      const { windowId } = await session.send('Browser.getWindowForTarget')
      await session.send('Browser.setWindowBounds', { windowId, bounds: { windowState: 'minimized' } })
    }
    return context
  }

  private async ensure(browser: Browser): Promise<BrowserContext> {
    if (this.context && this.running === browser) return this.context
    await this.close()
    if (this.signInOpen()) throw new Stop('signin_open')
    this.running = browser
    try {
      const context = await this.launch(browser, this.profile(browser))
      this.context = context
      context.on('close', () => {
        if (this.context !== context) return
        this.context = null
        this.running = null
      })
      // Anything that opens beside the page being read is closed, and gets
      // nothing from the network.
      context.on('page', (page) => {
        if (page !== this.page && !this.opening) void page.close().catch(() => undefined)
      })
      await context.route('**/*', async (route) => {
        const request = route.request()
        let ours = false
        try {
          ours = request.frame().page() === this.page
        } catch {
          // A request with no page of ours behind it.
        }
        await (ours ? route.continue() : route.abort('blockedbyclient')).catch(() => undefined)
      })
      return context
    } catch (error) {
      if (!this.context) this.running = null
      throw error instanceof Stop ? error : new Stop('crashed')
    }
  }

  private opening = false

  /** Closes our browser the proper way, so its sign-ins are kept. */
  async close(): Promise<void> {
    if (this.idle) clearTimeout(this.idle)
    this.idle = null
    const context = this.context
    const browser = this.running
    this.context = null
    if (context) {
      await context.close().catch(() => undefined)
      // Its processes let go of the profile a moment later.
      for (let i = 0; browser && i < 50 && inUse(this.profile(browser)); i++) await sleep(100)
    }
    this.running = null
  }

  /** For the app's own quit: stops a job in hand, then closes. */
  async quit(): Promise<void> {
    this.quitting = true
    this.over = true
    await Promise.race([this.close(), sleep(5000)])
  }

  // ---- a page -------------------------------------------------------------------------

  /** Opens one of the site's pages and waits until it is drawn and still. */
  private async open(browser: Browser, address: string): Promise<Snapshot> {
    const context = await this.ensure(browser)
    if (this.over) throw new Stop('timeout')
    this.opening = true
    let page: Page
    try {
      page = this.page = await context.newPage()
    } finally {
      this.opening = false
    }
    if (this.over) {
      await page.close().catch(() => undefined)
      throw new Stop('timeout')
    }
    page.setDefaultTimeout(10_000)
    // Every step of a move to another page is looked at before it goes out, a
    // redirect from the site's own server too: another address is never opened.
    const session = await context.newCDPSession(page)
    const { frameTree } = await session.send('Page.getFrameTree')
    session.on('Fetch.requestPaused', ({ requestId, frameId, request }) => {
      const stay = frameId !== frameTree.frame.id || onSite(this.site, request.url)
      if (!stay) {
        this.wandered = true
        this.strayed = URL.canParse(request.url) ? new URL(request.url).host : ''
      }
      void (stay
        ? session.send('Fetch.continueRequest', { requestId })
        : session.send('Fetch.failRequest', { requestId, errorReason: 'BlockedByClient' })
      ).catch(() => undefined)
    })
    await session.send('Fetch.enable', { patterns: [{ urlPattern: '*', resourceType: 'Document', requestStage: 'Request' }] })
    return this.settle(await page.goto(address, { waitUntil: 'domcontentloaded', timeout: 0 }))
  }

  private load(): Promise<Response | null> {
    return this.page!.reload({ waitUntil: 'domcontentloaded', timeout: 0 })
  }

  private async settle(response: Response | null, again = true): Promise<Snapshot> {
    await this.onOurs()
    const status = response?.status() ?? 200
    if (status === 404 || status === 410) throw new Stop('gone')
    await this.page!.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => undefined)
    let last = ''
    let same = 0
    let seen: Snapshot | null = null
    // The page as sent shows "Sign in" and "Join Campaign" to everybody until
    // its scripts have run, so nothing is believed before it stands still. On a
    // busy PC that takes a while: "Sign in" gets all the time there is, and a
    // second load, before it means that the person is signed out.
    let unsure = false
    for (const until = Date.now() + (this.deps.settleMs ?? SETTLE_MS); Date.now() < until; await sleep(250)) {
      seen = await this.snapshot()
      unsure = seen.signIn && !seen.password && !this.site.isSignIn(this.page!.url())
      const now = JSON.stringify(seen)
      same = now === last ? same + 1 : 0
      last = now
      if (seen.drawn && !unsure && same >= 3) break
    }
    // 403 and 429 are the site saying no to a program: the same rest as for a
    // robot check. 5xx is its own trouble.
    if (status === 403 || status === 429) throw new Stop('robot_check')
    if (status >= 500) throw new Stop('offline')
    if (unsure && again) return this.settle(await this.load(), false)
    if (!seen?.drawn) throw new Stop('changed')
    return seen
  }

  /** The page as it is now. Throws when it is on another address or shows a
   *  robot check; called before every press. */
  private async snapshot(): Promise<Snapshot> {
    await this.onOurs()
    const page = this.page!
    const seen = await page.evaluate(lookAt, this.site.words.signIn)
    if (isCheckTitle(seen.title)) throw new Stop('robot_check')
    for (const frame of page.frames()) {
      if (frame === page.mainFrame() || !isCheckFrame(frame.url())) continue
      const box = await frame.frameElement().then((el) => el.isVisible()).catch(() => false)
      if (box) throw new Stop('robot_check')
    }
    return seen
  }

  private async onOurs(): Promise<void> {
    if (this.over) throw new Stop('timeout')
    if (this.wandered || !onSite(this.site, this.page!.url())) {
      this.wandered = true
      await this.page?.close().catch(() => undefined)
      throw new Stop('changed')
    }
  }

  // ---- the jobs -------------------------------------------------------------------------

  /** Starts the browser once on a page of the app's own, so a PC that doesn't
   *  allow this is noticed before the switch goes on. */
  private async tryOut(browser: Browser): Promise<Record<string, unknown>> {
    this.known = null
    await this.exeOf(browser)
    const profile = join(this.deps.folder, `try-${process.pid}-${Date.now()}`)
    try {
      const context = await this.launch(browser, profile)
      try {
        const page = context.pages()[0] ?? (await context.newPage())
        await page.setContent('<title>Clips Kitty</title><p>Ready</p>')
        if ((await page.textContent('p')) !== 'Ready') throw new Stop('blocked')
      } finally {
        await context.close().catch(() => undefined)
      }
      return { works: true }
    } catch (error) {
      throw error instanceof Stop ? error : new Stop('blocked')
    } finally {
      try {
        rmSync(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 })
      } catch {
        // Windows still holds a file: gone at the next clean-up (tidy).
      }
    }
  }

  /** A plain window of the browser for the person to sign in, nothing
   *  automated in it. It may take the keyboard: they just asked for it. */
  private async signIn(browser: Browser, address: string): Promise<Record<string, unknown>> {
    if (!onSite(this.site, address)) throw new Stop('not_allowed')
    const exe = await this.exeOf(browser)
    await this.close()
    const profile = this.profile(browser)
    mkdirSync(profile, { recursive: true })
    const child = spawn(
      exe,
      [
        `--user-data-dir=${profile}`,
        '--no-first-run',
        '--no-default-browser-check',
        // Closing the window has to end it, or the app could never take over.
        '--disable-background-mode',
        ...(browser === 'msedge' ? [`--disable-features=${EDGE_SIGN_IN}`] : []),
        ...this.testArgs(),
        address
      ],
      { detached: true, stdio: 'ignore', env: this.childEnv() }
    )
    let failed = false
    child.on('error', () => (failed = true))
    child.unref()
    // One that is open already takes the address as a new tab.
    while (!inUse(profile)) {
      if (failed || child.exitCode !== null) throw new Stop('crashed')
      if (this.over) throw new Stop('timeout')
      await sleep(100)
    }
    return { started: true }
  }

  /** The campaign's page, signed in, with its data. */
  private async campaign(browser: Browser, uuid: string): Promise<{ seen: Snapshot; data: Record<string, unknown> }> {
    return this.checked(await this.open(browser, this.site.campaign(uuid)), uuid)
  }

  private async checked(seen: Snapshot, uuid: string): Promise<{ seen: Snapshot; data: Record<string, unknown> }> {
    const address = this.page!.url()
    if (this.site.isSignIn(address) || seen.password || seen.signIn) throw new Stop('signed_out')
    if (!this.site.isCampaign(address, uuid)) throw new Stop('changed')
    const scripts = await this.page!.evaluate(() => [...document.scripts].map((s) => s.textContent ?? ''))
    const data = this.site.data(scripts, uuid)
    if (!data) throw new Stop('changed')
    return { seen, data }
  }

  /** Joined, not joined, or null when the page doesn't say. */
  private joined(seen: Snapshot): boolean | null {
    const has = (word: string): boolean => seen.buttons.some((b) => b.text.toLowerCase() === word.toLowerCase())
    const [join, submit] = [has(this.site.words.join), has(this.site.words.submit)]
    return join === submit ? null : submit
  }

  private async read(browser: Browser, uuid: string): Promise<Record<string, unknown>> {
    const { seen, data } = await this.campaign(browser, uuid)
    const words = await this.page!.evaluate(() => (document.querySelector('main') ?? document.body).innerText)
    const lines = words.split('\n').map((l) => l.trim().slice(0, LINE_CHARS)).filter(Boolean).slice(0, LINES_MAX)
    return { joined: this.joined(seen), campaign: data, lines }
  }

  private mayGo(data: Record<string, unknown>, name: string): void {
    const why = notOpen(data)
    if (why) throw new Stop(why)
    if (!sameName(data.name, name)) throw new Stop('changed')
  }

  private async join(browser: Browser, uuid: string, name: string): Promise<Record<string, unknown>> {
    const { seen, data } = await this.campaign(browser, uuid)
    this.mayGo(data, name)
    const before = this.joined(seen)
    if (before) return { joined: true, already: true }
    if (before === null) throw new Stop('changed')
    await this.press(this.site.words.join, uuid)
    // The page changes when the site has it; one that never does is read
    // again all the same. Until then its button may say something else, and a
    // whole new page may come: loading it again before that would cut the join off.
    for (const until = Date.now() + 10_000; Date.now() < until; await sleep(250)) {
      const now = await this.snapshot().catch((error: unknown) => {
        if (!replaced(error)) throw error
        return null
      })
      if (now && (now.dialogs > seen.dialogs || this.joined(now))) break
    }
    await this.page!.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => undefined)
    const after = await this.checked(await this.settle(await this.load()), uuid)
    if (this.joined(after.seen) !== true) throw new Stop('changed')
    return { joined: true, already: false }
  }

  /** Presses the first button on show whose whole text is `word`, once, after
   *  one last look at the page. Throws only when nothing was pressed: the
   *  caller finds out on the page what a press did. */
  private async press(word: string, uuid: string, within: ElementHandle<HTMLElement> | null = null): Promise<void> {
    const seen = await this.snapshot()
    if (seen.password || seen.signIn) throw new Stop('signed_out')
    if (!this.site.isCampaign(this.page!.url(), uuid)) throw new Stop('changed')
    const root = within ?? (await this.page!.$('body'))!
    const button = (await root.evaluateHandle(firstButton, word)).asElement()
    if (!button || this.over) throw new Stop('changed')
    await button.click({ timeout: 5000, noWaitAfter: true }).catch(() => undefined)
  }

  /** The site's own form for a post's link. "in" and "refused" only when the
   *  page says so; after a press, everything else is "unknown", and the engine
   *  looks at the person's list before it does anything more. */
  private async submit(browser: Browser, uuid: string, name: string, url: string): Promise<Record<string, unknown>> {
    if (!isPostLink(url)) throw new Stop('not_allowed')
    const { seen, data } = await this.campaign(browser, uuid)
    this.mayGo(data, name)
    if (this.joined(seen) !== true) throw new Stop('changed')
    await this.press(this.site.words.submit, uuid)
    const form = await this.form()
    await form.box.fill(url)
    if (form.accept && !(await form.accept.isChecked())) await form.accept.check({ timeout: 5000 })
    if ((await form.box.inputValue()) !== url) throw new Stop('changed')
    const wordsOf = async (): Promise<string[]> =>
      (await form.dialog.innerText()).split('\n').map((l) => l.trim()).filter(Boolean)
    const before = new Set(await wordsOf())
    await this.press(this.site.words.submit, uuid, form.dialog)
    try {
      for (const until = Date.now() + 20_000; Date.now() < until; await sleep(250)) {
        await this.snapshot()
        // The site keeps a refused link in the box with its reason, and
        // clears the box or closes the form for one it took.
        if (!(await form.dialog.isVisible())) return { state: 'in', text: '' }
        const still = await form.box.inputValue({ timeout: 1000 }).catch(() => null)
        if (still === null) continue
        if (still === '') return { state: 'in', text: '' }
        const ready = (await form.dialog.evaluateHandle(firstButton, this.site.words.submit)).asElement() !== null
        const fresh = (await wordsOf()).filter((line) => !before.has(line))
        // A form that closed while its words were read gives them in other lines: that is no reason, it went in.
        const open = (await form.dialog.isVisible()) && (await form.box.inputValue({ timeout: 1000 })) !== ''
        if (open && ready && fresh.length) return { state: 'refused', text: fresh.join(' ').slice(0, 300) }
      }
    } catch {
      // It was pressed: whatever went wrong after that is not a "no".
    }
    return { state: 'unknown', text: '' }
  }

  /** The open form: the one dialog with one link box, the site's own tick at
   *  most, no file to pick and no password. */
  private async form(): Promise<{
    dialog: ElementHandle<HTMLElement>
    box: ElementHandle<HTMLInputElement>
    accept: ElementHandle<HTMLInputElement> | null
  }> {
    const page = this.page!
    const dialogs = page.locator('[role="dialog"]:visible, dialog[open]:visible')
    await dialogs.first().waitFor({ timeout: 10_000 })
    await sleep(500)
    const seen = await this.snapshot()
    if (seen.password) throw new Stop('signed_out')
    if ((await dialogs.count()) !== 1) throw new Stop('changed')
    const dialog = dialogs.first()
    const boxes = dialog.getByRole('textbox')
    const ticks = dialog.getByRole('checkbox')
    if ((await boxes.count()) !== 1 || (await ticks.count()) > 1 || (await dialog.locator('input[type="file"]').count())) {
      throw new Stop('changed')
    }
    const named = dialog.getByRole('textbox', { name: this.site.words.link })
    const accepted = dialog.getByRole('checkbox', { name: this.site.words.accept })
    if ((await named.count()) !== 1 || (await accepted.count()) !== (await ticks.count())) throw new Stop('changed')
    return {
      dialog: (await dialog.elementHandle()) as ElementHandle<HTMLElement>,
      box: (await named.elementHandle()) as ElementHandle<HTMLInputElement>,
      accept: (await accepted.count()) ? ((await accepted.elementHandle()) as ElementHandle<HTMLInputElement>) : null
    }
  }

  // ---- housekeeping ------------------------------------------------------------------------

  /** A picture of a page that did not look right, for the person who asks why.
   *  Of a Vyro page also its words: nobody has seen those pages yet. Never of
   *  a sign-in. Stays on this PC: the newest 10, a week at most. */
  private async keepPicture(name: string): Promise<void> {
    const words = this.site === this.sites.get('vyro')
    const page = this.page
    const there = !!page && !page.isClosed() && onSite(this.site, page.url())
    if (!there && !(words && this.strayed)) return
    const file = join(this.deps.folder, 'unclear', `${new Date().toISOString().replace(/[:.]/g, '-')}-${name}`)
    try {
      mkdirSync(join(this.deps.folder, 'unclear'), { recursive: true })
      if (!there) writeFileSync(`${file}.txt`, `It wanted to go to ${this.strayed}\n`)
      else if (!words) await page.screenshot({ path: `${file}.png`, timeout: 5000 })
      else if (!this.site.isSignIn(page.url()) && !(await page.$('input[type="password"]'))) {
        const { host, pathname, searchParams } = new URL(page.url())
        const text = await page.ariaSnapshot({ timeout: 5000 }).catch(() => '')
        writeFileSync(`${file}.txt`, `${host}${pathname} ${searchParams.get('c') ?? ''}\n\n${text.slice(0, 200_000)}\n`)
        await page.screenshot({ path: `${file}.png`, timeout: 5000 })
      }
    } catch {
      // No picture, then.
    }
    this.tidy()
  }

  /** Drops old pictures, and what a stopped try left behind. */
  tidy(): void {
    const drop = (path: string): void => {
      try {
        rmSync(path, { recursive: true, force: true })
      } catch {
        // Held by something: next time.
      }
    }
    const names = (folder: string): string[] => {
      try {
        return readdirSync(folder)
      } catch {
        return []
      }
    }
    for (const name of names(this.deps.folder)) if (name.startsWith('try-')) drop(join(this.deps.folder, name))
    const unclear = join(this.deps.folder, 'unclear')
    const kept = new Set([...new Set(names(unclear).map((name) => name.replace(/\.\w+$/, '')))].sort().reverse().slice(0, UNCLEAR_KEEP))
    names(unclear).forEach((name) => {
      const path = join(unclear, name)
      let old = true
      try {
        old = Date.now() - statSync(path).mtimeMs > UNCLEAR_MS
      } catch {
        // Gone already.
      }
      if (old || !kept.has(name.replace(/\.\w+$/, ''))) drop(path)
    })
  }
}

// ---- the engine's side of it -----------------------------------------------------------

export interface BridgeDeps {
  apiPort: number
  /** The bridge secret (CLIPS_KITTY_BRIDGE_SECRET), shared with the engine only. */
  secret: string
  browser: () => CampaignBrowser
  /** How often the engine is asked whether there is anything to do. */
  askMs?: number
  /** Told every answer of GET /automation (null: none), for ./allDay.ts. */
  heard?: (status: Record<string, unknown> | null) => void
}

/** Asks the engine for work, but only while a channel has Clipto Mining on
 *  (or something of it is left) or its switch-on box or fold is open. */
export function startCampaignBridge(deps: BridgeDeps): { box: (open: boolean) => void; stop: () => void } {
  const askMs = deps.askMs ?? 60_000
  let stopped = !deps.secret
  let boxOpen = false
  let on = false
  let asked = 0
  let wake: () => void = () => undefined
  const rest = (ms: number): Promise<void> =>
    new Promise((resolve) => {
      const timer = setTimeout(resolve, ms)
      wake = () => {
        clearTimeout(timer)
        resolve()
      }
    })
  const call = async (route: string, body: unknown, timeoutMs: number): Promise<Record<string, unknown> | null> => {
    try {
      const res = await fetch(`http://127.0.0.1:${deps.apiPort}${route}`, {
        ...(body === null ? {} : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Clips-Kitty-Bridge': deps.secret },
          body: JSON.stringify(body)
        }),
        signal: AbortSignal.timeout(timeoutMs)
      })
      return res.ok ? ((await res.json()) as Record<string, unknown>) : null
    } catch {
      return null
    }
  }
  void (async () => {
    while (!stopped) {
      if (Date.now() - asked >= askMs) {
        const status = await call('/automation', null, 5000)
        // An engine that is starting is asked again soon.
        asked = status ? Date.now() : Date.now() - askMs + Math.min(askMs, 10_000)
        on = status?.clipto === true
        deps.heard?.(status)
      }
      if (!on && !boxOpen) {
        await rest(Math.max(50, asked + askMs - Date.now()))
        continue
      }
      const browser = deps.browser()
      const view = await browser.view()
      // The engine learns with the next question that a sign-in window was closed.
      const answer = await call('/clipto/bridge/poll', { ...view, hold: view.signin_open ? 1 : 20 }, 30_000)
      if (!answer) {
        await rest(2000)
        continue
      }
      const job = answer.job as Job | null | undefined
      if (!job || typeof job.job !== 'string' || stopped) continue
      const done = { job: job.job, ...(await browser.run(job)) }
      for (let i = 0; i < 3 && !(await call('/clipto/bridge/done', done, 10_000)); i++) await sleep(1000)
    }
  })()
  return {
    box: (open) => {
      boxOpen = open
      wake()
    },
    stop: () => {
      stopped = true
      wake()
    }
  }
}

let browser: CampaignBrowser | null = null
let bridge: ReturnType<typeof startCampaignBridge> | null = null

/** At app start (index.ts, beside setupEditor). */
export function setupCampaignBrowser(deps: { apiPort: number; bridgeSecret: string } & Pick<BridgeDeps, 'heard'>): void {
  bridge = startCampaignBridge({
    heard: deps.heard,
    apiPort: deps.apiPort,
    secret: deps.bridgeSecret,
    browser: () => {
      if (!browser) {
        browser = new CampaignBrowser({ folder: join(app.getPath('userData'), 'campaign-browser') })
        browser.tidy()
      }
      return browser
    }
  })
  // The page says when its switch-on box, or the fold of a channel that has it
  // on, is open: both show the browsers and can open the sign-in window, also
  // while nothing is watched.
  let page: WebContents | null = null
  ipcMain.handle('campaign-browser:box', (event, open: unknown) => {
    bridge?.box(open === true)
    if (page === event.sender) return
    // A page that crashed or was loaded again has no box open.
    page = event.sender
    page.on('render-process-gone', () => bridge?.box(false))
    page.on('did-navigate', () => bridge?.box(false))
  })
}

/** On every way out of the app, beside closeEditor. A sign-in window the
 *  person has open is theirs and stays. */
export async function closeCampaignBrowser(): Promise<void> {
  bridge?.stop()
  await browser?.quit().catch(() => undefined)
}
