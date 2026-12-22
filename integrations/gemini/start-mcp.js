'use strict'
/**
 * Gemini CLI starts this file; gemini-extension.json in the root of this
 * repository names it. It finds Clips Kitty on this PC and hands the
 * conversation over to the app's own MCP server, `api.exe mcp`
 * (server/mcp.py). Nothing here makes clips or talks to the internet.
 *
 * When Clips Kitty is missing, or too old for AI apps, this file answers for
 * it with one tool that says what to do. Without that, Gemini would only say
 * that the connection failed.
 *
 * Node.js only, no packages: Gemini CLI already needs Node.js.
 */

const { execFileSync, spawn } = require('node:child_process')
const fs = require('node:fs')
const path = require('node:path')
const readline = require('node:readline')
const { PassThrough } = require('node:stream')

const STORE = 'https://apps.microsoft.com/detail/9NB6XT7DSQZZ'
const SITE = 'https://colingpt9.github.io/clips-studio/'

const MISSING =
  "Clips Kitty isn't on this PC yet. It is a free, open-source Windows app that turns long videos and " +
  `streams into Shorts, Reels and TikToks on the PC itself. Get it from the Microsoft Store (${STORE}) or ` +
  `from ${SITE}, open it once, then restart Gemini CLI.`
const NOT_WINDOWS =
  `Clips Kitty runs on Windows 10 and 11, and this computer runs something else. More about it: ${SITE}`
const TOO_OLD =
  'Clips Kitty is on this PC, but it did not answer Gemini CLI. AI apps can use it from version 2.0 on: ' +
  'update Clips Kitty, open it, then restart Gemini CLI.'

/** The engine inside a Clips Kitty folder. */
const engineIn = (folder) => path.win32.join(folder, 'resources', 'backend', 'api.exe')

/**
 * Every other folder Clips Kitty can be in: the one that is open now, the one
 * its installer was told to use, and the Microsoft Store's. One line each.
 * No double quotes in here: they would have to survive two command lines.
 */
const LOOK = [
  "$ErrorActionPreference = 'SilentlyContinue'",
  '[Console]::OutputEncoding = [Text.Encoding]::UTF8',
  "Get-Process -Name 'Clips Kitty' | ForEach-Object { Split-Path -Parent $_.Path }",
  "Get-ItemProperty 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'," +
    " 'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'" +
    " | Where-Object { $_.DisplayName -like 'Clips Kitty*' }" +
    ' | ForEach-Object { Split-Path -Parent $_.UninstallString.Split([char]34)[1] }',
  "Get-AppxPackage -Name 'ClipsStudio.ClipsStudio' | ForEach-Object { Join-Path $_.InstallLocation 'app' }"
].join('; ')

function askWindows(env) {
  const shell = path.win32.join(env.SystemRoot || 'C:\\Windows', 'System32\\WindowsPowerShell\\v1.0\\powershell.exe')
  const text = execFileSync(shell, ['-NoProfile', '-NonInteractive', '-Command', LOOK], {
    encoding: 'utf8',
    timeout: 20000,
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'ignore']
  })
  return text.split(/\r?\n/).map((line) => line.trim()).filter(Boolean)
}

/** The path of Clips Kitty's engine, or '' when it isn't on this PC. */
function findEngine({ env = process.env, exists = fs.existsSync, ask = askWindows } = {}) {
  // The usual places first: they need no question to Windows.
  // Gemini CLI passes on only some of the PC's variables when it runs strictly, and LOCALAPPDATA isn't one of them.
  const local = env.LOCALAPPDATA || (env.USERPROFILE && path.win32.join(env.USERPROFILE, 'AppData', 'Local'))
  const usual = [env.CLIPS_KITTY_FOLDER, local && path.win32.join(local, 'Programs', 'Clips Kitty')]
  for (const folder of usual) if (folder && exists(engineIn(folder))) return engineIn(folder)
  let others = []
  try {
    others = ask(env)
  } catch {
    // PowerShell is switched off on some work PCs. Then only the usual places count.
  }
  for (const folder of others) if (exists(engineIn(folder))) return engineIn(folder)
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
 * word (a version from before AI apps, a broken install), explain instead, and
 * answer what Gemini already asked.
 */
function handOver(command, args = ['mcp'], { input = process.stdin, output = process.stdout, explainWith = explain } = {}) {
  const app = spawn(command, args, { stdio: ['pipe', 'pipe', 'inherit'], windowsHide: true })
  const early = []
  let state = 'waiting'
  const pass = (chunk) => {
    if (state === 'waiting') early.push(chunk)
    app.stdin.write(chunk)
  }
  const failed = () => {
    if (state !== 'waiting') return
    state = 'failed'
    input.off('data', pass)
    explainWith(TOO_OLD, { input, output, early })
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

module.exports = { LOOK, MISSING, NOT_WINDOWS, TOO_OLD, explain, findEngine, handOver }
if (require.main === module) main()
