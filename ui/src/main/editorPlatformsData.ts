// The Phone preview's data for Clips Kitty Editor (editor suite, platform
// guides): what TikTok, Instagram Reels and YouTube Shorts draw over a Short,
// and each app's safe zone, as one file the editor reads
// (clips-kitty-platforms.json, beside its settings.json).
//
// Nothing here is a table of its own: the shapes, icons and look are the
// app's ui/src/renderer/src/lib/platformUi.json (what PlatformOverlay.tsx
// draws), and the safe zones are gaming/layouts.json's (LAYOUTS in
// gamingLayouts.ts, the same numbers video/caption_presets.py uses). This
// only puts them together in the editor's format, version 1.
//
// Pure, with no imports: tests/test_editor_platforms.py runs it under Node.

/** The file's name, in the editor's config folder (concat phone.rs reads
 *  host.dirs.config.join of this). */
export const PLATFORMS_FILE = 'clips-kitty-platforms.json'
export const PLATFORMS_FORMAT = 'clips-kitty-platforms'
/** A major: the editor reads 1 only, and treats anything else as no data.
 *  New optional fields keep 1; a change an old reader would misread is 2. */
export const PLATFORMS_VERSION = 1
/** The apps offered, in the picker's order (the editor's own "off" first). */
export const PLATFORM_ORDER = ['tiktok', 'reels', 'shorts'] as const

const ABOUT =
  "What TikTok, Instagram Reels and YouTube Shorts draw over a Short, and their safe zones, for Clips Kitty Editor's " +
  'Phone preview. Written by Clips Kitty before it starts the editor (ui/src/main/editorPlatforms.ts) from ' +
  'ui/src/renderer/src/lib/platformUi.json and gaming/layouts.json. Do not edit: it is rewritten.'

export interface PlatformUiSource {
  look: Record<string, unknown>
  icons: Record<string, unknown>
  shapes: Record<string, unknown[]>
}

export interface ZoneSource {
  label: string
  top: number
  bottom: number
  left: number
  right: number
}

export interface LayoutSource {
  canvas: readonly number[]
  safe_zones: Record<string, ZoneSource>
}

export interface EditorPlatform {
  label: string
  safe: { top: number; bottom: number; left: number; right: number }
  shapes: unknown[]
}

export interface EditorPlatforms {
  format: string
  version: number
  about: string
  canvas: [number, number]
  look: Record<string, unknown>
  icons: Record<string, unknown>
  order: string[]
  platforms: Record<string, EditorPlatform>
}

/** The editor's file from the app's own tables. Throws when one of the three
 *  apps is missing from either (a broken build, caught by the tests). */
export function buildEditorPlatforms(ui: PlatformUiSource, layouts: LayoutSource): EditorPlatforms {
  const platforms: Record<string, EditorPlatform> = {}
  for (const id of PLATFORM_ORDER) {
    const zone = layouts.safe_zones[id]
    const shapes = ui.shapes[id]
    if (!zone || !Array.isArray(shapes)) throw new Error(`no ${id} in the platform tables`)
    platforms[id] = {
      label: zone.label,
      safe: { top: zone.top, bottom: zone.bottom, left: zone.left, right: zone.right },
      shapes
    }
  }
  return {
    format: PLATFORMS_FORMAT,
    version: PLATFORMS_VERSION,
    about: ABOUT,
    canvas: [Number(layouts.canvas[0]), Number(layouts.canvas[1])],
    look: ui.look,
    icons: ui.icons,
    order: [...PLATFORM_ORDER],
    platforms
  }
}

/** The file's exact bytes (one space indents, a final newline): the same
 *  build always gives the same text, so an unchanged file is never rewritten. */
export function serializeEditorPlatforms(doc: EditorPlatforms): string {
  return JSON.stringify(doc, null, 1) + '\n'
}
