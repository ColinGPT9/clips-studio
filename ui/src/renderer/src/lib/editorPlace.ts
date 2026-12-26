/** What the Editor page tells AI Chat about itself: the words the
 *  panel sends with each message, so "this clip" means the clip open in
 *  Clips Kitty Editor, and no clip open is said plainly (otherwise the model
 *  answers about some other clip).
 *
 *  No imports, so tests run it with plain Node.
 */

/** The parts of an editor project (lib/api EditorProject) this needs. */
export interface ProjectForPlace {
  /** The project's id: an animation the panel asks for goes on it as a layer
   *  (server/api.py reads "editor project <id>" from this line). */
  id?: string
  name: string
  kind: 'clip' | 'video' | 'file'
  clip?: { id: number; video_id: string } | null
  video_id?: string | null
  clip_gone?: boolean
  layout?: { kind: 'gaming' | 'framing' } | null
}

const EDITOR = 'the Editor page (Clips Kitty Editor)'

/** Whether `where` (editorWhere's words) says a video is open in the editor:
 *  AI Chat can change it then. */
export function videoOpen(where: string): boolean {
  return where.startsWith(`${EDITOR}, with clip `) || where.startsWith(`${EDITOR}, editing `)
}

/** Names are cut to 80 characters, as the Clips page does. */
function named(name: string): string {
  const n = (name || '').replace(/\s+/g, ' ').trim().slice(0, 80)
  return n ? ` ("${n}")` : ''
}

/** `shownId` set but its project not read yet means one is being opened. */
export function editorWhere(project: ProjectForPlace | null, opening = false): string {
  if (!project) {
    return opening
      ? `${EDITOR}, opening a project; no clip is open yet`
      : `${EDITOR}, on its list of projects; no clip is open`
  }
  if (project.kind === 'clip' && project.clip) {
    const gaming = project.layout?.kind === 'gaming' ? '; a gaming clip, with gameplay, webcam and game UI as layers' : ''
    const gone = project.clip_gone ? '; that clip was deleted from the Library' : ''
    const id = project.id ? `; editor project ${project.id}` : ''
    return `${EDITOR}, with clip ${project.clip.id} of video ${project.clip.video_id} open${named(project.name)}${gaming}${gone}${id}`
  }
  if (project.kind === 'video' && project.video_id) {
    return `${EDITOR}, editing the whole video ${project.video_id}${named(project.name)}; no single clip is open`
  }
  return `${EDITOR}, editing a video file from this PC${named(project.name)}; no clip from the Library is open`
}
