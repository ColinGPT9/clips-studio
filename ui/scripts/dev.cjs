// Starts the desktop app from source (npm run dev).
//
// Two things are checked first, so a fresh checkout works after npm install:
// - Electron 45 needs Node.js 22.12 or newer. An older Node gets a plain
//   message instead of a confusing error from deep inside electron-vite.
// - Since Electron 42, npm install no longer downloads the Electron program.
//   electron-vite reads node_modules/electron/path.txt itself and stops with
//   "Electron uninstall" when it is missing, so the program is fetched once
//   here (about 110 MB) with Electron's own install.js. There is no
//   postinstall on purpose: CI and the installer build don't need it.

const fs = require('node:fs')
const path = require('node:path')
const { spawnSync } = require('node:child_process')

const MIN_NODE = [22, 12]

function nodeIsNewEnough(version) {
  const [major, minor] = String(version).replace(/^v/, '').split('.').map(Number)
  if (major !== MIN_NODE[0]) return major > MIN_NODE[0]
  return minor >= MIN_NODE[1]
}

function electronIsInstalled(electronDir) {
  const pathFile = path.join(electronDir, 'path.txt')
  if (!fs.existsSync(pathFile)) return false
  const exe = fs.readFileSync(pathFile, 'utf-8').trim()
  return exe !== '' && fs.existsSync(path.join(electronDir, 'dist', exe))
}

// Returns true when Electron is ready to start, false when it could not be fetched.
function ensureElectron(electronDir, env = process.env, run = spawnSync) {
  if (env.ELECTRON_OVERRIDE_DIST_PATH) return true
  if (electronIsInstalled(electronDir)) return true
  const installer = path.join(electronDir, 'install.js')
  if (!fs.existsSync(installer)) return false
  console.log('Downloading the Electron program once (about 110 MB)...')
  const result = run(process.execPath, [installer], { stdio: 'inherit', env })
  return result.status === 0 && electronIsInstalled(electronDir)
}

function main() {
  if (!nodeIsNewEnough(process.versions.node)) {
    console.error(
      `Clips Kitty needs Node.js 22.12 or newer to run from source. This is Node.js ${process.versions.node}. ` +
        'Install the current Node.js 22 LTS from nodejs.org, then run npm install and npm run dev again.'
    )
    return 1
  }

  // VS Code terminals inherit ELECTRON_RUN_AS_NODE=1 from the extension host,
  // which makes the Electron binary behave like plain Node and crash the app
  // at `app.whenReady` (app is undefined). Strip it before launching dev mode.
  delete process.env.ELECTRON_RUN_AS_NODE

  const electronDir = path.join(__dirname, '..', 'node_modules', 'electron')
  if (!fs.existsSync(path.join(electronDir, 'package.json'))) {
    console.error('Electron is not installed. Run npm install in the ui folder first.')
    return 1
  }
  if (!ensureElectron(electronDir)) {
    console.error(
      'The Electron program could not be downloaded. Check your internet connection, ' +
        'then delete ui/node_modules/electron, run npm install and npm run dev again.'
    )
    return 1
  }

  const result = spawnSync('npx', ['electron-vite', 'dev'], {
    stdio: 'inherit',
    shell: true,
    env: process.env
  })
  return result.status ?? 1
}

module.exports = { nodeIsNewEnough, electronIsInstalled, ensureElectron }

if (require.main === module) {
  process.exit(main())
}
