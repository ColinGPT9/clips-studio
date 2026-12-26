// Runs ui/src/main/campaignBrowser.ts outside Electron for the tests
// (tests/test_campaign_browser.py builds it with esbuild; `electron` is an
// empty stand-in). One command per POST: {do, ...} in, its answer out.
//
//   node host.cjs <profile folder> <file to write the port to>
import { createServer } from 'node:http'
import { renameSync, writeFileSync } from 'node:fs'
import { CampaignBrowser, startCampaignBridge, type Job } from '../../ui/src/main/campaignBrowser'

const [folder, portFile] = process.argv.slice(2)
let rules: Record<string, Record<string, string>> | null = null
let made = 0
/** How long each look at the registry takes, as on a busy PC. */
let slow = 0
const make = (more: { idleMs?: number; settleMs?: number; window?: 'none' | 'minimised' } = {}): CampaignBrowser => {
  made++
  return new CampaignBrowser({
    folder,
    ...(rules ? { registry: async (key) => new Promise((done) => setTimeout(() => done(rules![key] ?? {}), slow)) } : {}),
    ...more
  })
}
let browser = make()
let bridge: ReturnType<typeof startCampaignBridge> | null = null

const answers: Record<string, (a: Record<string, unknown>) => unknown> = {
  run: (a) => browser.run(a.job as Job),
  view: () => browser.view(),
  close: () => browser.close(),
  quit: () => browser.quit(),
  /** Starts over with these registry keys, times and window. */
  again: async (a) => {
    await browser.close()
    rules = (a.rules as typeof rules) ?? null
    slow = (a.registry_ms as number) ?? 0
    browser = make({ idleMs: a.idle_ms as number | undefined, settleMs: a.settle_ms as number | undefined, window: a.window as 'none' | 'minimised' | undefined })
  },
  /** Less waiting for a page, without starting the browser again. */
  patience: (a) => {
    ;(browser as unknown as { deps: { settleMs?: number } }).deps.settleMs = (a.settle_ms as number) ?? undefined
  },
  loaded: () => Object.keys(require.cache).some((name) => name.includes('playwright-core')),
  bridge: (a) => {
    made = 0
    bridge = startCampaignBridge({
      apiPort: a.port as number, secret: a.secret as string, askMs: a.ask_ms as number,
      browser: () => (made ? browser : (browser = make()))
    })
  },
  made: () => made,
  box: (a) => bridge?.box(a.open === true),
  stop: () => bridge?.stop()
}

const server = createServer((request, response) => {
  let body = ''
  request.on('data', (d) => (body += d))
  request.on('end', async () => {
    const asked = JSON.parse(body) as { do: string }
    const answer = await Promise.resolve(answers[asked.do](asked)).catch((e: Error) => ({ threw: e.message }))
    response.end(JSON.stringify(answer ?? null))
  })
})
server.listen(0, '127.0.0.1', () => {
  writeFileSync(`${portFile}.new`, String((server.address() as { port: number }).port))
  renameSync(`${portFile}.new`, portFile)
})
