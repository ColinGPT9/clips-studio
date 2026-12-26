// Vyro for Clipto Mining's background browser (./campaignBrowser.ts): its
// address, its words, and the only things that are ever pressed there.
//
// Nobody has seen Vyro's pages behind the sign-in yet. The words come from
// its own help pages, and a page is only used when it clearly is what this
// file says. Anything else is "changed": nothing is pressed, and what the
// page said is kept on this PC. When a word turns out to be another one,
// WORDS and what follows it are the only things to change.
//
// `eye` runs inside the page. It looks and never touches: every press goes
// through press(), after one more look at the address and for robot checks.
import type { ElementHandle, JSHandle, Page } from 'playwright-core'
import type { Reason } from './campaignBrowser'
import { isPostLink, loopback, replaced, type Site, type Snapshot } from './sites'

const WORDS = {
  out: ['log in', 'login', 'sign in', 'sign up'],
  mine: ['my campaigns'],
  posts: ['my submissions'],
  join: ['join campaign', 'join', 'join now'],
  submitPost: ['submit post'],
  locked: ['locked for new posts'],
  region: ['not available in your region'],
  useLink: ['use a link instead'],
  next: ['continue'],
  send: ['submit', 'submit post'],
  reject: ['reject all'],
  /** What stands before a part of a brief that isn't a heading. */
  labels: ['platforms', 'video length', 'hashtags', 'caption', 'audio', 'disclosure', 'content to use']
}
/** A platform's name beside an account. An X is only one on its own. */
const PLATFORM: Readonly<Record<string, RegExp>> = {
  youtube: /\byoutube\b/i, tiktok: /\btiktok\b/i, instagram: /\binstagram\b/i, x: /(?<![^\s(|,·:-])X(?![^\s)|,·:-])|\btwitter\b/
}
const RULES = /\b(rules?|requirements?|guidelines?|terms)\b/i

/** What the form's words mean after "Submit", sentence by sentence. They are
 *  a hint: whatever isn't a plain yes or a plain no is "unknown", and the
 *  person's own list decides. "24 hours", "approved" or "rejected" alone say
 *  nothing about this link. */
const PROBLEMS: readonly (readonly [string, RegExp])[] = [
  ['already', /^already (been )?submitted\b|\b(post|clip|link|video|this|it) (was|has|is|has been) already (been )?submitted\b|\balready submitted (this|the|your) (post|clip|link|video)\b/i],
  ['refused', /^(\w+: )?(platform not in this campaign|not allowed in this campaign|profile link\b|(\d+ )?blockers?\b)|\b(it|(this|that|your|the) (post|clip|link|video)) (is|was|has been|got) (rejected|refused|declined|not (allowed|accepted))\b/i],
  ['account', /^(\w+: )?wrong account\b/i],
  ['limit', /\bup to \d+\b.{0,60}\b(every|per|a|in) (24 hours|day)\b|\b(reached|hit|exceeded)\b.{0,40}\b(limit|maximum)\b|\bwait until\b.{0,60}\bapproved\b|\b(can['’]?t|cannot|no more)\b.{0,60}\b(until|24 hours|today)\b/i],
  ['again', /(can['’]?t|cannot|could(n['’]t| not)|unable to) (be )?process/i],
  ['closed', /locked for new posts|not available in your region/i]
]
const THANKS = '^(thanks?( you)?[,!.]? |success[,!:.]? )?'
const WHAT = '(post|clip|link|video|submission)'
const TAKEN = '(now )?(successfully )?(submitted|added|received|accepted)'
/** After it only words about the review: "New clip submitted by ..." is about somebody else's. */
const NO_MORE = '(\\W+(successfully|and|for|in|is|it|now|our|the|this|to|under|your|pending|awaiting|review|approval|queue|campaign))*\\W*$'
/** Somebody else's, another campaign's or an older one. */
const NOT_THIS = '(?!( by(?! (our|us|you|vyro|the team)\\b)| to (another|a different))\\b|.*\\b(minutes|hours?|days?|weeks?|months?|years?) ago\\b)'
const YES = new RegExp(`${THANKS}(your|this|the) (new )?${WHAT} (was|is|has been) ${TAKEN}\\b${NOT_THIS}` +
  `|${THANKS}((your|this|the) )?(new )?${WHAT} ((was|is|has been) )?${TAKEN}${NO_MORE}|^(successfully )?submitted${NO_MORE}` +
  `|\\b(you|we)(['’]ve| have)? (successfully )?(submitted|added|received|got) (your|this|the) ${WHAT}\\b${NOT_THIS}`, 'i')
/** In a message beside the form that is about an older clip. */
const NEWS = /\byour (post|clip|link|video) (is|was|has been|got) (rejected|refused|declined)\b/i
/** Said of some other time or post. */
const PERHAPS = /\b(if|when|whether|unless|until|once|before|after|may|might|will|already)\b/i
/** Beside a yes: it may not be the whole truth. */
const DOUBT = /\b(not|never|but|however|error|failed|wrong|unable|cannot|can['’]?t|almost|drafts?|below|one more|steps?)\b|n['’]t\b/i
/** Beside a no: this one may be in all the same. */
const PERHAPS_IN = /(?<!(\bnot|\bnever|\bbe|\bto|n['’]t) )\b(submitted(?! \d)|added|received|accepted|success\w*|thank\w*)\b/i

const ID = /^[a-z0-9][a-z0-9-]*-[A-Za-z0-9_-]{8}$/

/** The site under `env` (process.env; tests pass their own). */
export function vyro(env: Record<string, string | undefined>): Site {
  const app = loopback(env.CLIPS_KITTY_TEST_VYRO_APP_URL) || 'https://app.vyro.com'
  return {
    id: ID,
    origins: [app],
    home: `${app}/campaigns`,
    login: `${app}/login`,
    campaign: (id) => `${app}/campaigns?c=${encodeURIComponent(id)}`,
    isCampaign: (address, id) => idIn(address) === id && new URL(address).pathname.replace(/\/$/, '') === '/campaigns',
    isSignIn: (address) => URL.canParse(address) && /^\/(login|sign-?up)(\/|$)/i.test(new URL(address).pathname),
    words: { join: '', submit: '', link: /\b(link|url)\b/i, accept: RULES, signIn: WORDS.out },
    data: () => null
  }
}

/** The campaign an address names, or ''. */
const idIn = (address: string): string => (URL.canParse(address) && new URL(address).searchParams.get('c')) || ''

// ---- the eye: runs inside the page ------------------------------------------------

interface Ask {
  look: 'nav' | 'campaign' | 'form' | 'list' | 'options' | 'cards'
  words: typeof WORDS
  title?: string
  id?: string
  /** The dialogs that were open before the form was. */
  old?: JSHandle<Element[]>
  /** The form, once it is known. */
  form?: ElementHandle<Element>
}

interface Choice {
  kind: 'select' | 'radio' | 'list'
  name: string
  value: string
  options: string[]
  /** The first of its elements in `els`. */
  at: number
}

interface Said {
  /** The dialogs open, the privacy box not counted. */
  dialogs: number
  /** How many there are to press: `els.press`. */
  press: number
  nav: number
  out: boolean
  privacy: boolean
  kind: '' | 'join' | 'joined' | 'locked' | 'region'
  lines: string[]
  links: { url: string; text: string; under: string }[]
  icons: string[]
  gone: boolean
  boxes: { name: string; value: string }[]
  ticks: { name: string; on: boolean }[]
  files: string[]
  /** Something to fill in that isn't one of the above. */
  odd: number
  choices: Choice[]
  buttons: { what: 'useLink' | 'next' | 'send' | 'connect'; name: string; on: boolean }[]
  /** Whether the title stands in the form, and another campaign's address does. */
  titled: boolean
  other: boolean
  loud: string[]
  options: string[]
  rows: { url: string; state: string; note: string }[]
  /** Why the list may not be the whole one. */
  partly: string
  empty: boolean
}

function eye(ask: Omit<Ask, 'old' | 'form'> & { old?: Element[]; form?: Element }): { said: Said; els: Record<string, Element[]> } {
  const { words } = ask
  const even = (text: string | null | undefined): string => (text ?? '').replace(/\s+/g, ' ').trim()
  const low = (text: string | null | undefined): string => even(text).toLowerCase()
  const all = (root: Element, what: string): HTMLElement[] => [...root.querySelectorAll<HTMLElement>(what)]
  const shown = (el: Element): boolean => {
    const r = el.getBoundingClientRect()
    return r.width > 0 && r.height > 0 && el.checkVisibility({ visibilityProperty: true, opacityProperty: true })
  }
  const PRESS = 'button, a, [role="button"], [role="link"], [role="tab"]'
  const said: Said = {
    dialogs: 0, press: 0, nav: 0, out: false, privacy: false, kind: '', lines: [], links: [], icons: [], gone: false, boxes: [], ticks: [], files: [],
    odd: 0, choices: [], buttons: [], titled: false, other: false, loud: [], options: [], rows: [], partly: '', empty: false
  }
  const done = (): { said: Said; els: Record<string, Element[]> } => {
    said.press = els.press.length
    return { said, els }
  }
  const els: Record<string, Element[]> = { frame: [], press: [], form: [], dialogs: [], boxes: [], ticks: [], files: [], choices: [], buttons: [], options: [] }
  /** What a link or button says: its words, or its name when it is an icon. */
  const wordsOf = (el: HTMLElement): string => low(el.innerText) || low(el.getAttribute('aria-label'))
  /** Whether it stands inside a link or button, as a card in a list does. */
  const carded = (el: Element): boolean => !!el.parentElement?.closest('a, button, [role="button"], [role="link"]')
  const pressables = (root: Element, wanted: string[], counted = false): HTMLElement[] =>
    all(root, PRESS).filter((el) => !carded(el) && wanted.includes(counted ? wordsOf(el).replace(/\s*\(?\d+\)?$/, '') : wordsOf(el)) && shown(el))
  const can = (el: HTMLElement): boolean => !(el as HTMLButtonElement).disabled && el.getAttribute('aria-disabled') !== 'true'
  const linesOf = (el: HTMLElement): string[] => el.innerText.split('\n').map((l) => even(l).slice(0, 600)).filter(Boolean).slice(0, 600)
  const HEADS = 'h1, h2, h3, h4, h5, h6, [role="heading"]'
  const titles = (root: Element): HTMLElement[] => all(root, HEADS).filter((h) => low(h.innerText) === low(ask.title) && !carded(h) && shown(h))
  const phrase = (root: Element, wanted: string[]): boolean => {
    const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
    while (walk.nextNode()) {
      const at = walk.currentNode.parentElement
      if (at && wanted.includes(low(walk.currentNode.textContent)) && !at.closest('a, button, [role="button"], [role="link"]') && shown(at)) return true
    }
    return false
  }
  /** The campaign a link goes to, or ''. */
  const goesTo = (a: Element): string => {
    if (!a.matches('a[href]') || !URL.canParse((a as HTMLAnchorElement).href)) return ''
    const to = new URL((a as HTMLAnchorElement).href)
    return to.searchParams.get('c') || /^\/campaigns\/([^/]+)\/?$/.exec(to.pathname)?.[1] || ''
  }
  /** Whether it holds the way to another campaign. */
  const others = (root: Element): boolean => all(root, 'a[href]').some((a) => !['', ask.id].includes(goesTo(a)))

  const seen = all(document.body, '[role="dialog"], [role="alertdialog"], dialog[open]').filter((d) => shown(d) || all(d, '*').some(shown))
  const isPrivacy = (d: Element): boolean => /privacy|cookie/i.test((d as HTMLElement).innerText) && pressables(d, words.reject).length === 1
  const dialogs = seen.filter((d) => !isPrivacy(d))
  els.dialogs = dialogs
  said.dialogs = dialogs.length
  const privacy = seen.filter(isPrivacy)
  said.privacy = privacy.length > 0
  const mine = pressables(document.body, words.mine, true)
  said.nav = mine.length
  said.out = pressables(document.body, words.out).length > 0
  // A toast says it outside the form.
  said.loud = all(document.body, '[role="alert"], [role="status"], [aria-live="polite"], [aria-live="assertive"]').filter(shown).flatMap(linesOf)
  if (ask.look === 'nav') {
    els.press = said.privacy ? pressables(privacy[0], words.reject) : mine
    return done()
  }

  if (ask.look === 'options') {
    const lists = all(document.body, '[role="listbox"]').filter(shown)
    if (lists.length === 1) els.options = all(lists[0], '[role="option"]').filter((o) => shown(o) && can(o))
    said.options = (els.options as HTMLElement[]).map((o) => even(o.innerText))
    return done()
  }

  if (ask.look === 'cards') {
    // The one link or button that is this campaign's card.
    els.press = all(document.body, PRESS).filter((el) => !carded(el) && shown(el) && ['', ask.id].includes(goesTo(el)) &&
      (wordsOf(el) === low(ask.title) || all(el, '*').some((part) => low(part.innerText) === low(ask.title))))
    if (els.press.some(goesTo)) els.press = els.press.filter(goesTo)
    return done()
  }

  if (ask.look === 'campaign') {
    const joins = (root: Element): HTMLElement[] => pressables(root, words.join)
    const submits = (root: Element): HTMLElement[] => pressables(root, words.submitPost)
    const signs = (root: Element): boolean => joins(root).length + submits(root).length > 0 || phrase(root, words.locked) || phrase(root, words.region)
    let frames: Element[] = []
    if (dialogs.length) frames = dialogs.length === 1 ? dialogs : []
    else {
      for (const h of titles(document.body)) {
        let part: Element | null = h.parentElement
        while (part && part !== document.documentElement && !signs(part)) part = part.parentElement
        if (part && part !== document.documentElement) frames.push(part)
      }
      frames = [...new Set(frames)]
    }
    const frame = frames.length === 1 && titles(frames[0]).length === 1 ? frames[0] : null
    if (!frame) return done()
    els.frame = [frame]
    const [join, submit] = [joins(frame), submits(frame)]
    if (phrase(frame, words.region)) said.kind = 'region'
    else if (phrase(frame, words.locked)) said.kind = 'locked'
    else if (join.length === 1 && !submit.length && can(join[0]) && !others(frame)) {
      // The button belongs to the title, not to a card that stands beside it.
      let part: Element | null = join[0].parentElement
      while (part && !all(part, HEADS).some((h) => !carded(h) && shown(h))) part = part.parentElement
      if (part && titles(part).length === 1) [said.kind, els.press] = ['join', join]
    } else if (submit.length === 1 && !join.length && can(submit[0])) [said.kind, els.press] = ['joined', submit]

    // The brief may stand beside the title and its button: everything around
    // them that isn't the page's own frame or a list of other campaigns.
    const listed = (root: Element): boolean => others(root) || root.matches('body, html') ||
      all(root, HEADS).some((h) => carded(h) && shown(h)) || joins(root).length + submits(root).length > join.length + submit.length ||
      all(root, 'nav, header[role="banner"], body > header').length > 0
    let whole = frame as HTMLElement
    while (!dialogs.length && whole.parentElement && !listed(whole.parentElement)) whole = whole.parentElement
    said.lines = linesOf(whole)
    let under = ''
    const head = (text: string): void => {
      under = low(text).replace(/:$/, '')
    }
    const walk = document.createTreeWalker(whole, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT)
    while (walk.nextNode()) {
      const node = walk.currentNode
      if (!(node instanceof HTMLElement || node instanceof SVGElement)) {
        const text = low(node.textContent).replace(/:$/, '')
        if (words.labels.includes(text) && node.parentElement && !node.parentElement.closest(HEADS) && shown(node.parentElement)) head(text)
      } else if (node.matches(HEADS) && shown(node)) head((node as HTMLElement).innerText)
      else if (node.matches('a[href]') && shown(node)) {
        const url = (node as HTMLAnchorElement).href
        if (/^https?:/.test(url) && said.links.length < 200) said.links.push({ url: url.slice(0, 1000), text: even((node as HTMLElement).innerText).slice(0, 300), under })
      } else if (under === 'platforms') {
        const name = even(node.getAttribute('aria-label') ?? node.getAttribute('alt') ?? node.getAttribute('title') ?? (node.tagName === 'svg' ? node.querySelector('title')?.textContent : ''))
        if (name && shown(node) && said.icons.length < 20) said.icons.push(name.slice(0, 80))
      }
    }
    return done()
  }

  if (ask.look === 'form') {
    const box = 'input:not([type]), input[type="text"], input[type="url"], input[type="search"], textarea'
    const usable = (root: Element): boolean => all(root, box).some(shown) || pressables(root, words.useLink).length > 0
    const fresh = dialogs.filter((d) => !ask.old?.includes(d))
    let form: Element | null = ask.form ?? null
    if (form) {
      if (!form.isConnected || !(shown(form) || all(form, '*').some(shown)) || fresh.some((d) => d !== form)) form = null
    } else if (fresh.length) form = fresh.length === 1 ? fresh[0] : null
    else if (dialogs.length) form = dialogs.length === 1 && usable(dialogs[0]) ? dialogs[0] : null
    else form = all(document.body, 'main').find((m) => shown(m) && usable(m)) ?? null
    if (!form) {
      said.gone = true
      said.loud.push(...fresh.flatMap(linesOf))
      return done()
    }
    els.form = [form]
    said.lines = linesOf(form as HTMLElement)
    const labelOf = (el: HTMLElement): string => even([
      ...[...((el as HTMLInputElement).labels ?? [])].map((l) => l.innerText), el.getAttribute('aria-label') ?? '',
      ...(el.getAttribute('aria-labelledby') ?? '').split(' ').map((id) => (id && document.getElementById(id)?.innerText) || ''),
      el.getAttribute('placeholder') ?? ''
    ].join(' '))
    /** On show itself, or through its label: sites hide the real tick and file box. */
    const there = (el: HTMLElement): boolean => shown(el) || [...((el as HTMLInputElement).labels ?? [])].some(shown)
    const put = (name: string, el: Element): number => els[name].push(el) - 1
    const heading = (el: Element): string => {
      const group = el.closest<HTMLElement>('[role="radiogroup"], fieldset')
      return group ? labelOf(group) || even(group.querySelector('legend')?.innerText) : ''
    }
    for (const el of all(form, 'input, textarea, select, [contenteditable="true"], [role="textbox"], [role="combobox"], [role="checkbox"], [role="radio"], button[aria-haspopup="listbox"]')) {
      const input = el as HTMLInputElement
      const type = el.tagName === 'INPUT' ? input.type : ''
      if (type === 'hidden' || el.getAttribute('aria-hidden') === 'true') continue
      if (type === 'file') {
        // Hidden as a rule: the part around it that people see is what counts.
        const around = el.parentElement as HTMLElement
        if (there(el) || (around !== form && shown(around) && !!even(around.innerText))) {
          said.files.push(input.accept)
          put('files', el)
        }
      } else if (type === 'checkbox' || el.getAttribute('role') === 'checkbox') {
        if (!there(el)) continue
        said.ticks.push({ name: labelOf(el) || even(el.closest<HTMLElement>('label')?.innerText), on: type ? input.checked : el.getAttribute('aria-checked') === 'true' })
        put('ticks', el)
      } else if (type === 'radio' || el.getAttribute('role') === 'radio') {
        if (!there(el)) continue
        const name = heading(el)
        const option = labelOf(el) || even(el.innerText)
        const at = put('choices', el)
        let group = said.choices.find((c) => c.kind === 'radio' && c.name === name)
        if (!group) said.choices.push((group = { kind: 'radio', name, value: '', options: [], at }))
        group.options.push(option)
        if (type ? input.checked : el.getAttribute('aria-checked') === 'true') group.value = option
      } else if (!shown(el)) continue
      else if (el.tagName === 'SELECT') {
        const pick = el as unknown as HTMLSelectElement
        const empty = (o: HTMLOptionElement | undefined): boolean => !o || o.disabled || !o.value
        said.choices.push({ kind: 'select', name: labelOf(el), value: empty(pick.selectedOptions[0]) ? '' : even(pick.selectedOptions[0].text),
          options: [...pick.options].map((o) => (empty(o) ? '' : even(o.text))), at: put('choices', el) })
      } else if (el.tagName !== 'INPUT' && (el.getAttribute('role') === 'combobox' || el.getAttribute('aria-haspopup') === 'listbox')) {
        const value = even(el.innerText)
        said.choices.push({ kind: 'list', name: labelOf(el), value: /^(select|choose|pick)\b/i.test(value) ? '' : value, options: [], at: put('choices', el) })
      } else if (el.matches(box) && el.getAttribute('role') !== 'combobox') {
        said.boxes.push({ name: labelOf(el), value: input.value })
        put('boxes', el)
      } else said.odd++
    }
    const connect = all(form, PRESS).filter((el) => shown(el) && !carded(el) && /^(connect|link) (?!.*\b(another|new|instead)\b)/.test(wordsOf(el)))
    for (const [what, found] of [['useLink', pressables(form, words.useLink)], ['next', pressables(form, words.next)],
      ['send', pressables(form, words.send)], ['connect', connect]] as const) {
      for (const el of found) {
        said.buttons.push({ what, name: even(el.innerText) || even(el.getAttribute('aria-label')), on: can(el) })
        put('buttons', el)
      }
    }
    said.titled = titles(form).length > 0 || phrase(form, [low(ask.title)])
    said.other = others(form)
    return done()
  }

  // The person's own list of posts in this campaign.
  const tabs = pressables(document.body, words.posts, true)
  els.press = tabs
  said.titled = titles(document.body).length > 0
  const marked = (el: Element): boolean => ['aria-selected', 'aria-current', 'aria-pressed'].some((n) => !['', 'false'].includes(el.getAttribute(n) ?? ''))
  const open = tabs.length === 1 && marked(tabs[0])
  said.kind = open ? 'joined' : ''
  // Without a part of its own for the list, the page around it: the brief may
  // stand there too, so only links to a post count, never one to a channel.
  const panels = all(document.body, '[role="tabpanel"]')
  const panel = panels.length ? panels.find(shown) : (dialogs[0] ?? all(document.body, 'main').find(shown) ?? document.body) as HTMLElement
  if (!panel) return done()
  const stateOf = (text: string): string =>
    /\bnot approved\b|\brejected\b/i.test(text) ? 'refused' : /\bin review\b|\bpending\b|\bwaiting for (views|review)\b/i.test(text) ? 'waiting'
      : /^earning\b|\bapproved\b/i.test(text) ? 'approved' : ''
  const POST = new RegExp('^https://([\\w-]+\\.)*(youtube\\.com/(watch\\?|shorts/|live/)|youtu\\.be/|(vm|vt)\\.tiktok\\.com/|tiktok\\.com/(@[^/]+/(video|photo)|t)/|' +
    'instagram\\.com/([^/]+/)?(p|reels?|tv)/|(x|twitter)\\.com/[^/]+/status/).', 'i')
  const isPost = (a: HTMLElement): boolean => POST.test((a as HTMLAnchorElement).href)
  const posts = all(panel, 'a[href]').filter((a) => shown(a) && isPost(a))
  const GROUP = /^(earning|in review|pending|not approved)\s*[(·:]?\s*(\d+)?\)?$/i
  const groups = all(panel, `${HEADS}, summary, legend`).filter((h) => shown(h) && GROUP.test(even(h.innerText)))
  const rows = new Map<Element, string>()
  for (const a of posts) {
    // The largest part around the link that holds no other post and no heading of a group.
    const url = (a as HTMLAnchorElement).href
    const alone = (part: Element | null | undefined): boolean => !!part && part !== panel && panel.contains(part) &&
      !posts.some((p) => (p as HTMLAnchorElement).href !== url && part.contains(p)) && !groups.some((g) => part.contains(g))
    let row: HTMLElement = a
    while (row.parentElement && alone(row.parentElement)) row = row.parentElement
    // A list with one post in it: the post's own part, not the whole list.
    const own = a.closest<HTMLElement>('li, tr, [role="row"], [role="listitem"], article')
    rows.set(own && alone(own) ? own : row, url)
  }
  const perGroup = new Map<Element, number>()
  for (const [row, url] of rows) {
    const lines = linesOf(row as HTMLElement)
    const group = groups.filter((g) => g.compareDocumentPosition(row) & Node.DOCUMENT_POSITION_FOLLOWING).pop()
    if (group) perGroup.set(group, (perGroup.get(group) ?? 0) + 1)
    const own = lines.find((l) => stateOf(l))
    const state = own ? stateOf(own) : group ? stateOf(even(group.innerText)) : ''
    const note = lines.filter((l) => l !== own && !/^https?:|^[\d.,:/\s$%km]+(views?|likes?|comments?)?$/i.test(l) && l !== even(posts.find((p) => (p as HTMLAnchorElement).href === url)?.innerText)).join(' ')
    said.rows.push({ url, state, note: state === 'refused' ? note.slice(0, 300) : '' })
  }
  els.options = [...rows.keys()].slice(-1)
  said.empty = !rows.size && linesOf(panel).some((l) => /^(no (posts|submissions|clips)\b|you (haven['’]t|have not) (submitted|posted)\b|nothing (here )?yet)/i.test(l))
  const inRow = (el: Element): boolean => [...rows.keys()].some((r) => r.contains(el))
  const partly = (why: string, is: boolean): void => {
    if (is && !said.partly) said.partly = why
  }
  // Another part of the page is open than their own list.
  partly('tab', tabs.length === 1 && !open && all(tabs[0].closest('[role="tablist"], nav, ul') ?? tabs[0].parentElement ?? tabs[0], PRESS).some(marked))
  partly('more', all(panel, PRESS).some((b) => shown(b) && !inRow(b) &&
    /^((load|show|see|view) (more|all)\b.*|next( page)?|older|[›»>]|(page )?\d+)$/.test(low(b.getAttribute('aria-label')) || wordsOf(b))))
  partly('filter', all(panel, `${PRESS}, [role="radio"], [role="option"], option`).some((b) => (shown(b) || b.tagName === 'OPTION') && !inRow(b) &&
    /^(youtube|tiktok|instagram|x|twitter)\b/.test(wordsOf(b) || low(b.textContent)) &&
    (['aria-pressed', 'aria-selected', 'aria-checked'].some((n) => b.getAttribute(n) === 'true') || (b as HTMLOptionElement).selected === true)))
  partly('state', said.rows.some((r) => !r.state))
  partly('no link', all(panel, 'li, tr, [role="row"], [role="listitem"], article').some((r) =>
    shown(r) && !rows.has(r) && !inRow(r) && ![...rows.keys()].some((k) => r.contains(k)) && !r.querySelector('th, [role="columnheader"], [role="tab"]') && !groups.some((g) => r.contains(g)) && !!even(r.innerText)))
  partly('counts', groups.some((g) => {
    const count = GROUP.exec(even(g.innerText))?.[2]
    return count !== undefined && Number(count) !== (perGroup.get(g) ?? 0)
  }))
  partly('states', all(panel, '*').filter((el) => !el.children.length && shown(el) && /^(earning|in review|pending|not approved)$/i.test(even(el.innerText)) &&
    !inRow(el) && !el.closest(`${PRESS}, ${HEADS}, summary, legend, option, th`)).length > 0)
  return done()
}

// ---- the jobs ------------------------------------------------------------------------

/** What the browser lends: one page, always looked at before it is used. */
export interface Hands {
  page: () => Page
  site: Site
  open: (address: string) => Promise<Snapshot>
  again: () => Promise<Snapshot>
  /** Throws on another address, a robot check, or when the job is over. */
  look: () => Promise<Snapshot>
  keep: () => Promise<void>
  stop: (why: Reason) => Error
  settleMs: number
}

interface Seen {
  said: Said
  els: JSHandle<Record<string, Element[]>>
}

const sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms))
const same = (one: string, other: string): boolean => {
  const even = (text: string): string => text.replace(/\s+/g, ' ').trim().toLowerCase()
  return even(one) !== '' && even(one) === even(other)
}

/** One Vyro job on one page. */
export class Vyro {
  private readonly hands: Hands
  private rejected = false      // the privacy box, once a page
  constructor(hands: Hands) {
    this.hands = hands
  }

  /** Whether the person is signed in. Neither yes nor no is "changed". */
  async signedIn(): Promise<Record<string, unknown>> {
    const seen = await this.hands.open(this.hands.site.home)
    if (this.isOut(seen)) return { signed_in: false }
    const { said } = await this.wait({ look: 'nav' }, ({ said: s }) => s.nav > 0 || s.out)
    if (said.nav > 0 && !said.out) return { signed_in: true }
    if (said.out) return { signed_in: false }
    throw this.hands.stop('changed')
  }

  async read(id: string, title: string): Promise<Record<string, unknown>> {
    const { said } = await this.campaign(id, title, await this.hands.open(this.hands.site.campaign(id)))
    return { joined: said.kind === 'joined', lines: said.lines, links: said.links, icons: said.icons }
  }

  async join(id: string, title: string): Promise<Record<string, unknown>> {
    const seen = await this.campaign(id, title, await this.hands.open(this.hands.site.campaign(id)))
    if (seen.said.kind === 'joined') return { joined: true, already: true }
    await this.press(seen, 'press', 0, () => this.isHere(id))
    let asked = false
    // Its button is grey, or gone, until the site has it, and then a whole new
    // page may come: loading it again before that would cut the join off.
    for (const until = Date.now() + 10_000; Date.now() < until; await sleep(250)) {
      const now = await this.look({ look: 'campaign', title, id }).catch((error: unknown) => {
        if (!replaced(error)) throw error
        return null
      })
      if (!now) continue
      asked = now.said.dialogs > seen.said.dialogs
      if (asked || !['join', ''].includes(now.said.kind)) break
    }
    // A question nobody has seen is not answered, but its words are kept.
    if (asked) await this.hands.keep()
    await this.hands.page().waitForLoadState('networkidle', { timeout: 5000 }).catch(() => undefined)
    const after = await this.campaign(id, title, await this.hands.again())
    if (after.said.kind !== 'joined') throw this.hands.stop('changed')
    return { joined: true, already: false }
  }

  // ---- the form -----------------------------------------------------------------------

  /** Puts one link in, once. `state` is "in", one of PROBLEMS, "needs_file",
   *  or "unknown": something was pressed and the page didn't say for sure what
   *  came of it. `pressed` is false when nothing was sent at all. */
  async submit(id: string, title: string, given: { url: string; platform: string; account: string; file: string }): Promise<Record<string, unknown>> {
    const { url, platform, account, file } = given
    if (!isPostLink(url)) throw this.hands.stop('not_allowed')
    const start = await this.campaign(id, title, await this.hands.open(this.hands.site.campaign(id)))
    if (start.said.kind !== 'joined') throw this.hands.stop('changed')
    const old = await start.els.evaluateHandle((els) => els.dialogs)
    await this.press(start, 'press', 0, () => this.isHere(id))

    const ask: Ask = { look: 'form', title, id, old, words: WORDS }
    let now = await this.wait(ask, ({ said }) => !said.gone)
    if (now.said.gone) throw this.hands.stop('changed')
    ask.form = await this.el(now, 'form', 0)
    /** What was done, each at most once. */
    const done = new Set<string>()
    let sent = false        // "Continue" or "Submit" was pressed
    let last = false        // it was "Submit"
    let before = new Set<string>()      // the words there at that press
    /** What the words since then say, '' when nothing. */
    const told = ({ said }: Seen): { state: string; text: string } => {
      const open = !said.gone && (said.boxes.length > 0 || said.buttons.length > 0)
      // A page that went on to something else: only what is about the link.
      const lines = [...new Set([...said.lines, ...said.loud])].filter((l) => !before.has(l) && (said.lines.includes(l) || !NEWS.test(l)) &&
        (open || said.loud.includes(l) || verdict([l], true)))
      const state = verdict(lines, open)
      return { state, text: state === 'in' ? '' : lines.join(' ').slice(0, 300) }
    }
    const answer = (state: string, text = ''): Record<string, unknown> => ({ state, text, ...(sent ? {} : { pressed: false }) })
    try {
      // Half a minute for each step: Vyro reads the link, or the file goes up.
      const patience = 2.5 * this.hands.settleMs
      for (let until = Date.now() + patience, steps = 0; steps < 10 && Date.now() < until; await sleep(250)) {
        now = await this.wait(ask, () => true, 3000)
        const { said } = now
        if (last) {
          const first = told(now)
          if (!first.state) continue
          // More may stand there a moment later: a problem below the yes, or a form that closes.
          await sleep(500)
          const { state } = told(await this.look(ask))
          if (first.state === 'unknown' || (state !== first.state && (state || first.state !== 'in'))) break
          return answer(first.state, first.text)
        }
        if (said.gone) {
          if (!sent) throw this.hands.stop('changed')
          continue
        }
        // What the form still offers is done first: until then its words are a part of it.
        const go = said.buttons.map((b, i) => ({ ...b, i })).filter((b) => b.what === 'send' || (b.what === 'next' && !sent))
        const next = await this.step(now, { done, sent, id, title, url, platform, account, file, go })
        if (next === 'wait') continue
        if (next === 'needs_file' || next === 'account') return answer(next)
        steps++
        if (next === 'next' || next === 'send') {
          before = new Set([...said.lines, ...said.loud])
          sent = true
          last = next === 'send'
        }
        until = Date.now() + patience
      }
      if (!last && !now.said.gone) {
        // Nothing is left to do, and it can't be sent: it may say why. Before
        // any press that is never the last word about a link.
        if (offers(now.said, platform)) return answer('account')
        const { state, text } = told(now)
        if (sent ? !['', 'in', 'unknown'].includes(state) : ['limit', 'account'].includes(state)) return answer(state, text)
      }
    } catch (error) {
      // It was pressed: whatever went wrong after that is not a "no".
      if (!sent) throw error
    }
    if (!sent) throw this.hands.stop('changed')
    await this.hands.keep()
    return answer('unknown')
  }

  /** The next thing the form wants, done; "wait" when it wants nothing yet. */
  private async step(now: Seen, job: { done: Set<string>; sent: boolean; id: string; title: string; url: string; platform: string; account: string
    file: string; go: { what: string; on: boolean; i: number }[] }): Promise<string> {
    const { said } = now
    const { done } = job
    const changed = (): Error => this.hands.stop('changed')
    const once = (what: string): void => {
      if (done.has(what)) throw changed()
      done.add(what)
    }
    const useLink = said.buttons.findIndex((b) => b.what === 'useLink')
    if (useLink >= 0 && !said.boxes.length) {
      if (done.has('useLink')) return 'wait'
      once('useLink')
      await this.press(now, 'buttons', useLink)
      return 'useLink'
    }
    if (said.odd || said.boxes.length > 1 || said.ticks.length > 1 || said.files.length > 1) throw changed()
    if (said.boxes.length && !this.hands.site.words.link.test(said.boxes[0].name)) throw changed()
    const kinds = said.choices.map((c) => (/campaign/i.test(c.name) || (!c.name && c.options.some((o) => same(o, job.title))) ? 'campaign'
      : /account|profile|channel/i.test(c.name) ? 'account' : ''))
    if (kinds.includes('') || new Set(kinds).size !== kinds.length) throw changed()
    const linked = done.has('link')

    const campaign = said.choices[kinds.indexOf('campaign')]
    if (campaign && (!same(campaign.value, job.title) || campaign.options.filter((o) => same(o, job.title)).length > 1)) {
      if (job.sent) throw changed()
      once('campaign')
      if (!(await this.choose(now, campaign, (options) => only(options, (o) => same(o, job.title))))) throw changed()
      return 'campaign'
    }
    /** Whether the form is this campaign's: looked at before anything goes into it. */
    const mine = (): boolean => !said.other && (campaign ? same(campaign.value, job.title) : said.titled || idIn(this.hands.page().url()) === job.id)

    if (said.boxes.length && !linked) {
      if (!mine() || job.sent) throw changed()
      once('link')
      const box = await this.el(now, 'boxes', 0)
      await this.hands.look()
      await box.fill(job.url, { timeout: 5000 })
      return 'link'
    }
    const chooser = said.choices[kinds.indexOf('account')]
    if (chooser && (linked || !said.boxes.length) && !done.has('account')) {
      const options = chooser.options.filter(Boolean)
      if (chooser.kind !== 'list' && !options.length) return 'wait'
      if (job.sent) throw changed()
      once('account')
      if (await this.choose(now, chooser, (all) => account(all, job.account, job.platform), true)) return 'account chosen'
      if (offers(said, job.platform, true)) return 'account'
      throw changed()
    }
    if (!linked) return 'wait'
    if (said.files.length && !done.has('file')) {
      if (said.files[0] && !/video|\.mp4/i.test(said.files[0])) throw changed()
      if (!job.file) return 'needs_file'
      once('file')
      const box = await this.el(now, 'files', 0)
      await this.hands.look()
      await box.setInputFiles(job.file, { timeout: 30_000 })
      return 'file'
    }
    if (said.ticks.length && !said.ticks[0].on) {
      if (!RULES.test(said.ticks[0].name)) throw changed()
      once('tick')
      await this.press(now, 'ticks', 0)
      return 'tick'
    }
    const [button, more] = job.go
    if (more) throw changed()
    if (!button?.on) return 'wait'
    if (!mine() || (said.boxes.length && said.boxes[0].value !== job.url)) throw changed()
    await this.press(now, 'buttons', button.i)
    return button.what
  }

  /** Takes one option of a choice. `pick` gives its number, or -1: then
   *  nothing is taken, and the answer is false. */
  private async choose(now: Seen, choice: Choice, pick: (options: string[]) => number, keep = false): Promise<boolean> {
    if (choice.kind === 'list') {
      await this.press(now, 'choices', choice.at)
      const open = await this.wait({ look: 'options' }, ({ said }) => said.options.length > 0, 5000)
      const at = pick(open.said.options)
      if (at >= 0) await this.press(open, 'options', at)
      return at >= 0
    }
    const at = pick(choice.options)
    if (at < 0) return false
    if (keep && same(choice.options[at], choice.value)) return true
    if (choice.kind === 'radio') {
      await this.press(now, 'choices', choice.at + at)
      return true
    }
    const box = await this.el(now, 'choices', choice.at)
    await this.hands.look()
    await (box as ElementHandle<HTMLSelectElement>).selectOption({ index: at }, { timeout: 5000 })
    return true
  }

  // ---- the person's own list -----------------------------------------------------------------

  /** Their posts in this campaign. `complete` only when the list shows that
   *  it is the whole one: "not there" may lead to a second press. */
  async links(id: string, title: string): Promise<Record<string, unknown>> {
    const ask: Omit<Ask, 'words'> = { look: 'list', title, id }
    const seen = await this.hands.open(this.hands.site.campaign(id))
    if (this.isOut(seen)) throw this.hands.stop('signed_out')
    const tab = ({ said }: Seen): boolean => said.titled && said.press === 1
    let now = await this.wait(ask, tab, 5000)
    if (now.said.out) throw this.hands.stop('signed_out')
    if (!tab(now)) {
      const nav = await this.wait({ look: 'nav' }, ({ said }) => said.nav > 0)
      if (nav.said.nav !== 1) throw this.hands.stop('changed')
      await this.press(nav, 'press', 0)
      const cards = await this.wait({ look: 'cards', title, id }, ({ said }) => said.press > 0)
      if (cards.said.press !== 1) throw this.hands.stop('changed')
      await this.press(cards, 'press', 0)
      now = await this.wait(ask, tab)
      if (!tab(now)) throw this.hands.stop('changed')
    }
    if (now.said.kind !== 'joined') await this.press(now, 'press', 0)
    await sleep(500)
    const some = ({ said }: Seen): boolean => said.rows.length > 0 || said.empty
    now = await this.wait(ask, some)
    // A list may say that it is empty until it has loaded.
    for (const until = Date.now() + 5000; now.said.empty && Date.now() < until; await sleep(250)) now = await this.wait(ask, some, 3000)
    // A long list may bring its rest while it is looked through. One link can
    // stand there twice, with two answers: both are told.
    const rows = new Map<string, Said['rows'][number]>()
    const add = (more: Said['rows']): void => more.forEach((r) => rows.set(`${r.url} ${r.state}`, r))
    add(now.said.rows)
    for (let i = 0, size = 0; i < 20 && rows.size > size; i++) {
      size = rows.size
      const bottom = await this.el(now, 'options', 0).catch(() => null)
      await bottom?.scrollIntoViewIfNeeded({ timeout: 2000 }).catch(() => undefined)
      await sleep(600)
      now = await this.wait(ask, () => true, 3000)
      add(now.said.rows)
    }
    const { said } = now
    const other = idIn(this.hands.page().url())
    if (!said.titled || (other && other !== id)) throw this.hands.stop('changed')
    const complete = !said.partly && (rows.size > 0 || said.empty)
    if (!complete) await this.hands.keep()
    return { complete, posts: [...rows.values()], why: said.partly }
  }

  // ---- looking and pressing ----------------------------------------------------------------------

  private isOut(seen: Snapshot): boolean {
    return seen.password || seen.signIn || this.hands.site.isSignIn(this.hands.page().url())
  }

  private isHere(id: string): boolean {
    return this.hands.site.isCampaign(this.hands.page().url(), id)
  }

  /** The open campaign, joined or not; every other page has its reason. */
  private async campaign(id: string, title: string, seen: Snapshot): Promise<Seen> {
    if (this.isOut(seen)) throw this.hands.stop('signed_out')
    const now = await this.wait({ look: 'campaign', title, id }, ({ said }) => said.kind !== '' || said.out)
    if (now.said.out) throw this.hands.stop('signed_out')
    if (!this.isHere(id) || !now.said.kind) throw this.hands.stop('changed')
    if (now.said.kind === 'region') throw this.hands.stop('region')
    if (now.said.kind === 'locked') throw this.hands.stop('ended')
    return now
  }

  private async look(ask: Omit<Ask, 'words'>): Promise<Seen> {
    await this.hands.page().waitForLoadState('domcontentloaded').catch(() => undefined)      // a new page has no body at first
    const seen = await this.hands.look()
    if (seen.password || this.hands.site.isSignIn(this.hands.page().url())) throw this.hands.stop('signed_out')
    const both = await this.hands.page().evaluateHandle(eye, { ...ask, words: WORDS } as Ask)
    return { said: await both.evaluate((b) => b.said), els: await both.evaluateHandle((b) => b.els) }
  }

  /** Looks until the page stands still and is what `good` wants, or the time
   *  is over: then the last look counts. The privacy box is answered with its
   *  own "Reject All" when it is in the way. A press may load a whole new page
   *  instead of changing this one: then the new one is looked at, and the
   *  dialogs of the one before are no longer there. Never once the form is
   *  known: what was filled in went with its page. */
  private async wait(ask: Omit<Ask, 'words'>, good: (seen: Seen) => boolean, ms = this.hands.settleMs): Promise<Seen> {
    let last = ''
    for (const until = Date.now() + ms; ; await sleep(250)) {
      let now: Seen
      try {
        now = await this.look(ask)
        if (now.said.privacy && !this.rejected) {
          this.rejected = true
          await this.press(await this.look({ look: 'nav' }), 'press', 0)
          continue
        }
      } catch (error) {
        if (ask.form || !replaced(error) || Date.now() >= until) throw error
        delete ask.old
        this.rejected = false
        last = ''
        continue
      }
      const words = JSON.stringify(now.said)
      if ((words === last && good(now)) || Date.now() >= until) return now
      last = words
    }
  }

  private async el(seen: Seen, name: string, at: number): Promise<ElementHandle<HTMLElement>> {
    const found = (await seen.els.evaluateHandle((els, [n, i]) => els[n as string][i as number], [name, at])).asElement()
    if (!found) throw this.hands.stop('changed')
    return found as ElementHandle<HTMLElement>
  }

  /** The one place that presses. A press that fails may still have worked:
   *  the page says what came of it. */
  private async press(seen: Seen, name: string, at: number, may: () => boolean = () => true): Promise<void> {
    const found = await this.el(seen, name, at)
    const now = await this.hands.look()
    if (now.password) throw this.hands.stop('signed_out')
    if (!may()) throw this.hands.stop('changed')
    await found.click({ timeout: 5000, noWaitAfter: true }).catch(() => undefined)
  }
}

/** What the form's new words say: "in", one of PROBLEMS, "unknown" when they
 *  can be read both ways, '' when they say nothing. `open`: the form is still
 *  there. A no is only one then, with nothing beside it that may be a yes. */
export function verdict(lines: string[], open: boolean): string {
  const said = lines.flatMap((l) => l.split(/(?<=[.!?])\s+/)).map((s) => s.replace(/^[^\p{L}\p{N}]+/u, ''))
  const no = PROBLEMS.find(([state, words]) => said.some((s) =>
    words.test(s) && (['already', 'limit', 'closed'].includes(state) || !PERHAPS.test(s))))?.[0] ?? ''
  if (no === 'already') return no       // the list is asked at once
  if (said.some((s) => YES.test(s) && !PERHAPS.test(s))) return no || said.some((s) => DOUBT.test(s)) ? 'unknown' : 'in'
  return no && (!open || said.some((s) => PERHAPS_IN.test(s))) ? 'unknown' : no
}

/** Whether the form offers to connect an account of this platform. `named`:
 *  only when it says so, else also one that names no platform at all. */
function offers(said: Said, platform: string, named = false): boolean {
  return said.buttons.some((b) => b.what === 'connect' && (names(b.name, platform) || (!named && !names(b.name))))
}

/** Whether a text names this platform, or any. An @name is no platform's. */
function names(text: string, platform?: string): boolean {
  const plain = text.replace(/@\S+/g, ' ')
  return Object.entries(PLATFORM).some(([p, word]) => (!platform || p === platform) && word.test(plain))
}

/** The number of the one that fits, or -1 for none or several. */
function only(options: string[], fits: (option: string) => boolean): number {
  const found = options.map((o, i) => (o && fits(o) ? i : -1)).filter((i) => i >= 0)
  return found.length === 1 ? found[0] : -1
}

/** Which account a clip was posted from: only this platform's where they say
 *  whose they are, then the one with that name, then the only one left. */
export function account(options: string[], name: string, platform: string): number {
  const ours = options.some((o) => names(o, platform)) ? (o: string) => names(o, platform) : (o: string) => !names(o)
  const plain = (text: string): string => text.trim().toLowerCase().replace(/^@/, '')
  const named = (o: string): boolean => name.trim() !== '' && ours(o) && (plain(o) === plain(name) || o.split(/[\s·|,()]+/).some((w) => plain(w) === plain(name)))
  return options.some((o) => o && named(o)) ? only(options, named) : only(options, ours)
}
