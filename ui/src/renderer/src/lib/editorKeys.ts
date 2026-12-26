/** Ctrl+Z on the app's own page while Clips Kitty Editor shows a project.
 *  After an AI Chat reply the keys are on the page, and "Ctrl+Z takes it back"
 *  did nothing there.
 *
 *  No imports, so tests run it with plain Node.
 */

/** Ctrl+Z, by the letter, or by the key where the layout has no Latin one. */
export function isUndoKey(e: { key: string; code: string; ctrlKey: boolean; altKey: boolean; shiftKey: boolean; metaKey: boolean }): boolean {
  if (!e.ctrlKey || e.altKey || e.shiftKey || e.metaKey) return false
  const key = e.key.toLowerCase()
  return key === 'z' || (!/^[a-z]$/.test(key) && e.code === 'KeyZ')
}

/** Inputs with no text to undo. */
const NO_TEXT = new Set(['button', 'checkbox', 'radio', 'range', 'color', 'file', 'submit', 'reset', 'image'])

/** Whether what has the keys keeps its own Ctrl+Z: any text field, except AI
 *  Chat's message box while nothing is typed in it. */
export function keepsOwnUndo(
  el: { tagName?: string; type?: string; value?: string; isContentEditable?: boolean; hasAttribute?: (name: string) => boolean } | null
): boolean {
  if (!el) return false
  if (el.isContentEditable) return true
  const tag = (el.tagName ?? '').toLowerCase()
  if (tag !== 'textarea' && (tag !== 'input' || NO_TEXT.has(el.type ?? 'text'))) return false
  return !(el.hasAttribute?.('data-assistant-input') && !el.value)
}
