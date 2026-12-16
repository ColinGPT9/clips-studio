// Hands Clips Kitty Editor its Phone preview's data (editor suite, platform
// guides): clips-kitty-platforms.json in the editor's config folder, the
// same folder as its settings.json (editorKeys.ts editorSettingsPath: a
// `portable` folder beside the program, else %APPDATA%\com.clipskitty.editor).
//
// A file rather than a message: it is there before the editor's first paint,
// it outlives every restart (scale change, a project switch, a prepared
// start) without being sent again, an older editor simply never reads it,
// and no command-line flag is added (an older editor refuses unknown ones).
//
// Written from the app's own tables (editorPlatformsData.ts), only when its
// bytes differ, beside the file and moved over it. A failure is a warning,
// never a failed start: the editor then shows its Phone preview as off.
import { mkdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import platformUi from '../renderer/src/lib/platformUi.json'
import { LAYOUTS } from '../renderer/src/lib/gamingLayouts'
import { editorSettingsPath } from './editorKeys'
import { buildEditorPlatforms, PLATFORMS_FILE, serializeEditorPlatforms, type PlatformUiSource } from './editorPlatformsData'

export type PlatformsOutcome = 'written' | 'current' | 'nowhere' | 'failed'

/** The file's text, from the app's tables. */
export function editorPlatformsText(): string {
  return serializeEditorPlatforms(buildEditorPlatforms(platformUi as unknown as PlatformUiSource, LAYOUTS))
}

/** `text` at `path`, written only when the file there differs, beside it and
 *  moved over it so the editor never reads half a file. */
export function writeIfChanged(path: string, text: string): 'written' | 'current' {
  try {
    if (readFileSync(path, 'utf8') === text) return 'current'
  } catch {
    // not there yet, or unreadable: written
  }
  mkdirSync(dirname(path), { recursive: true })
  const staging = `${path}.${process.pid}.kitty.part`
  try {
    writeFileSync(staging, text, 'utf8')
    renameSync(staging, path)
  } catch (e) {
    try {
      unlinkSync(staging)
    } catch {
      // nothing left behind
    }
    throw e
  }
  return 'written'
}

/** Place the Phone preview's data for the editor at `exe`. Never throws. */
export function placeEditorPlatforms(exe: string, env: Record<string, string | undefined>): PlatformsOutcome {
  try {
    const settings = editorSettingsPath(exe, env)
    if (!settings) return 'nowhere'
    return writeIfChanged(join(dirname(settings), PLATFORMS_FILE), editorPlatformsText())
  } catch (e) {
    console.warn(`the editor's phone preview data was not written: ${(e as Error).message}`)
    return 'failed'
  }
}
