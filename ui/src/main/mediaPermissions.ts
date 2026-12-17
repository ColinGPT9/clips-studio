// Which web permissions the app's windows get (AI Chat's microphone).
//
// Electron grants every permission a page asks for unless the app says
// otherwise. AI Chat's microphone (components/MicButton.tsx) needs one:
// recording sound. So the app now says, for every page in its session:
//
// - The app's own page (the bundled renderer, file:, or the Vite dev server
//   in development), in its main frame, may record SOUND: a `media` request
//   for audio only. A request that includes the camera or the screen is
//   refused.
// - The app's own page keeps the two other things it already uses: writing
//   text to the clipboard (Copy buttons) and full screen (the video player).
// - Everything else is refused: any other page (the donate window, a site a
//   link might load) gets nothing, and the app's own page gets nothing else.
//
// Windows itself can still block the microphone (Settings > Privacy >
// Microphone); the page says so in plain words (lib/dictation.ts micProblem).
//
// This file holds the decisions only, with no Electron at run time, so they
// are tested in Node (tests/test_ui_ai_chat_mic.py); index.ts installs them.
import type { Session } from 'electron'

/** What the app's own page may do besides recording sound. */
export const OWN_PAGE_ALLOWED: readonly string[] = ['clipboard-sanitized-write', 'fullscreen']

/** Whether a URL or origin is the app's own page: the bundled renderer
 *  (file:) or, in development only, the dev server's origin. */
export function isOwnPage(url: string | undefined | null, devUrl?: string | null): boolean {
  const value = String(url ?? '')
  if (!value) return false
  if (value.startsWith('file:')) return true
  if (!devUrl) return false
  try {
    const dev = new URL(devUrl).origin
    return dev !== 'null' && new URL(value).origin === dev
  } catch {
    return false
  }
}

/** A permission request (setPermissionRequestHandler): allowed or not. */
export function allowRequest(
  permission: string,
  details: { requestingUrl?: string; isMainFrame?: boolean; mediaTypes?: string[] } | undefined,
  devUrl?: string | null
): boolean {
  if (!isOwnPage(details?.requestingUrl, devUrl)) return false
  if (permission === 'media') {
    const types = details?.mediaTypes ?? []
    return details?.isMainFrame !== false && types.length > 0 && types.every((type) => type === 'audio')
  }
  return OWN_PAGE_ALLOWED.includes(permission)
}

/** A permission check (setPermissionCheckHandler): allowed or not. */
export function allowCheck(
  permission: string,
  requestingOrigin: string,
  details: { mediaType?: string; securityOrigin?: string; isMainFrame?: boolean } | undefined,
  devUrl?: string | null
): boolean {
  const origin = requestingOrigin || details?.securityOrigin || ''
  if (!isOwnPage(origin, devUrl)) return false
  if (permission === 'media') return details?.mediaType === 'audio'
  return OWN_PAGE_ALLOWED.includes(permission)
}

/** Installs the decisions on a session (the app's default one). */
export function setupMediaPermissions(ses: Session, devUrl?: string | null): void {
  ses.setPermissionRequestHandler((_webContents, permission, callback, details) => {
    callback(
      allowRequest(
        permission,
        details as { requestingUrl?: string; isMainFrame?: boolean; mediaTypes?: string[] },
        devUrl
      )
    )
  })
  ses.setPermissionCheckHandler((_webContents, permission, requestingOrigin, details) =>
    allowCheck(
      permission,
      requestingOrigin,
      details as { mediaType?: string; securityOrigin?: string; isMainFrame?: boolean },
      devUrl
    )
  )
}
