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
const make = (more: { idleMs?: number; window?: 'none' | 'minimised' } = {}): CampaignBrowser => {
  made++
  return new CampaignBrowser({
    folder,
    ...(rules ? { registry: async (key) => rules![key] ?? {} } : {}),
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
  /** Starts over with these registry keys, idle time and window. */
  again: async (a) => {
    await browser.close()
    rules = (a.rules as typeof rules) ?? null
    browser = make({ idleMs: a.idle_ms as number | undefined, window: a.window as 'none' | 'minimised' | undefined })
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
