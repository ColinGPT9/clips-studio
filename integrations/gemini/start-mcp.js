'use strict'
/**
 * Gemini CLI starts this file; gemini-extension.json in the root of this
 * repository names it. It finds Clips Kitty on this PC and hands the
 * conversation over to the app's own MCP server, `api.exe mcp`
 * (server/mcp.py). Nothing here makes clips or talks to the internet.
 *
 * When Clips Kitty is missing, too old for AI apps, or can't be started, this
 * file answers for it with one tool that says what to do. Without that, Gemini would only say
 * that the connection failed.
 *
 * Node.js only, no packages: Gemini CLI already needs Node.js.
 */

const { execFileSync, spawn } = require('node:child_process')
const fs = require('node:fs')
const path = require('node:path')
const readline = require('node:readline')
const { PassThrough } = require('node:stream')

const SITE = 'https://colingpt9.github.io/clips-studio/'

const MISSING =
  "Clips Kitty isn't on this PC yet. It is a free, open-source Windows app that turns long videos and " +
  `streams into Shorts, Reels and TikToks on the PC itself. Get the setup program from ${SITE}, ` +
  "open Clips Kitty once, then restart Gemini CLI. (The Microsoft Store version can't be used from Gemini CLI yet.) " +
  'If it is here already, in a folder of your own, set CLIPS_KITTY_FOLDER to that folder.'
const NOT_WINDOWS =
  `Clips Kitty runs on Windows 10 and 11, and this computer runs something else. More about it: ${SITE}`
const NO_ANSWER =
  'Clips Kitty is on this PC, but it did not answer Gemini CLI. AI apps can use it from version 2.0 on: if yours is ' +
  'older, update Clips Kitty. If it is not, check that Clips Kitty itself still opens, and install it again from ' +
  `${SITE} if it does not. Then restart Gemini CLI.`
const BLOCKED =
  'Clips Kitty is on this PC, but Windows does not let Gemini CLI start it. That is so with the Microsoft Store ' +
  `version: other programs can't start it. The version from ${SITE} works: install that one, open it, then restart ` +
  'Gemini CLI. If yours is that version already, look whether a security program blocks it.'

/** The engine inside a Clips Kitty folder. */
const engineIn = (folder) => path.win32.join(folder, 'resources', 'backend', 'api.exe')

/** What the Windows registry answers to one question, or '' when it knows nothing. Takes about 30 ms. */
function askRegistry(question) {
  const reg = path.win32.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'reg.exe')
  try {
    const options = { encoding: 'utf8', timeout: 4000, windowsHide: true, stdio: ['ignore', 'pipe', 'ignore'] }
    return execFileSync(reg, ['query', ...question], options)
  } catch {
    return '' // reg.exe also fails when it finds nothing
  }
}

const UNINSTALL = 'Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall'
const STORE_APPS =
  'HKCU\\Software\\Classes\\Local Settings\\Software\\Microsoft\\Windows\\CurrentVersion\\AppModel\\Repository\\Packages'

/** The folder somebody set by hand: quotes around it, or the path of Clips Kitty.exe itself, are fine too. */
function chosenFolder(value = '') {
  const folder = value.trim().replace(/^"|"$/g, '')
  return /\.exe$/i.test(folder) ? path.win32.dirname(folder) : folder
}

/** Every folder Clips Kitty can be in, the quickest question first. */
function* folders(env, ask) {
  yield chosenFolder(env.CLIPS_KITTY_FOLDER)
  // Gemini CLI passes on only a few of the PC's variables when it runs strictly, and LOCALAPPDATA isn't one of them.
  const local = env.LOCALAPPDATA || (env.USERPROFILE && path.win32.join(env.USERPROFILE, 'AppData', 'Local'))
  yield local && path.win32.join(local, 'Programs', 'Clips Kitty')
  yield env.ProgramFiles && path.win32.join(env.ProgramFiles, 'Clips Kitty')
  // A folder somebody chose in the setup program.
  for (const root of ['HKCU', 'HKLM']) {
    const said = ask([`${root}\\${UNINSTALL}`, '/s', '/f', 'Uninstall Clips Kitty.exe', '/d'])
    for (const [, folder] of said.matchAll(/"([^"]+)\\Uninstall Clips Kitty\.exe"/gi)) yield folder
  }
  // The Microsoft Store's folder. Windows won't let us start that one: found last, it gets its own explanation.
  for (const key of ask([STORE_APPS, '/f', 'ClipsStudio.ClipsStudio_', '/k']).match(/^HKEY_.*\S/gm) || []) {
    const root = /PackageRootFolder\s+REG_SZ\s+(.*\S)/.exec(ask([key, '/v', 'PackageRootFolder']))
    if (root) yield path.win32.join(root[1], 'app')
  }
}

/** The path of Clips Kitty's engine, or '' when it isn't on this PC. */
function findEngine({ env = process.env, exists = fs.existsSync, ask = askRegistry } = {}) {
  for (const folder of folders(env, ask)) if (folder && exists(engineIn(folder))) return engineIn(folder)
  return ''
}

/** Answer Gemini here, in Clips Kitty's place: one tool that says what to do. */
function explain(message, { input = process.stdin, output = process.stdout, early = [] } = {}) {
  const { version } = require('../../gemini-extension.json')
  const send = (id, body) => output.write(JSON.stringify({ jsonrpc: '2.0', id, ...body }) + '\n')
  const answers = {
    initialize: (params) => ({
      protocolVersion: params.protocolVersion || '2025-06-18',
      capabilities: { tools: { listChanged: false } },
      serverInfo: { name: 'clips-kitty', version },
      instructions: message
    }),
    ping: () => ({}),
    'tools/list': () => ({
      tools: [
        {
          name: 'clips_kitty_help',
          description:
            "Clips Kitty isn't ready on this PC. Use this when someone wants clips, Shorts, Reels or TikToks " +
            'from a video: it says what they have to do first.',
          inputSchema: { type: 'object', properties: {} }
        }
      ]
    }),
    'tools/call': () => ({ content: [{ type: 'text', text: message }] })
  }
  const all = new PassThrough()
  for (const chunk of early) all.write(chunk)
  if (input.readableEnded) all.end()
  else input.pipe(all)
  readline.createInterface({ input: all }).on('line', (line) => {
    let asked
    try {
      asked = JSON.parse(line)
    } catch {
      return
    }
    // A message without an id is a notification, and those are never answered.
    if (!asked || asked.id === undefined || asked.id === null) return
    const answer = Object.hasOwn(answers, asked.method) ? answers[asked.method] : null
    if (answer) send(asked.id, { result: answer(asked.params || {}) })
    else send(asked.id, { error: { code: -32601, message: `Unknown method: ${asked.method}` } })
  })
}

/**
 * Let the app's own MCP server talk to Gemini. If it ends before its first
 * word (a version from before AI apps, a broken install) or can't be started at
 * all, explain instead, and answer what Gemini already asked.
 */
function handOver(command, args = ['mcp'], { input = process.stdin, output = process.stdout, start = spawn } = {}) {
  const why = (error) => (['EPERM', 'EACCES'].includes(error?.code) ? BLOCKED : NO_ANSWER)
  let app
  try {
    app = start(command, args, { stdio: ['pipe', 'pipe', 'inherit'], windowsHide: true })
  } catch (error) {
    // Node throws some errors here, EPERM among them, and sends others as an 'error' event.
    return explain(why(error), { input, output })
  }
  const early = []
  let state = 'waiting'
  const pass = (chunk) => {
    if (state === 'waiting') early.push(chunk)
    app.stdin.write(chunk)
  }
  const failed = (error) => {
    if (state !== 'waiting') return
    state = 'failed'
    input.off('data', pass)
    explain(why(error), { input, output, early })
  }
  input.on('data', pass)
  input.on('end', () => app.stdin.end())
  app.stdin.on('error', () => {}) // it ended first; 'close' below deals with that
  app.stdout.on('data', (chunk) => {
    state = 'talking'
    early.length = 0
    output.write(chunk)
  })
  app.on('error', failed)
  app.on('close', (code) => {
    if (state === 'talking') process.exitCode = code || 0
    if (state === 'talking') input.destroy()
    failed()
  })
  return app
}

function main() {
  if (process.platform !== 'win32') return explain(NOT_WINDOWS)
  const engine = findEngine()
  return engine ? handOver(engine) : explain(MISSING)
}

module.exports = { BLOCKED, MISSING, NO_ANSWER, NOT_WINDOWS, explain, findEngine, handOver }
if (require.main === module) main()
