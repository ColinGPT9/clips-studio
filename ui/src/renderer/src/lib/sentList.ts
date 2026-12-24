/** The list of videos to add, after some of them were sent.
 *
 *  What went in is gone. What was refused stays, with the reason. A row that
 *  wasn't sent, or holds another video by now, stays as it is: sending takes a
 *  few seconds, and the list can be filled further meanwhile. */
export function afterSending<T extends { key: string; url: string; path: string | null; error?: string }>(
  rows: T[],
  sent: T[],
  refused: Map<string, string>
): T[] {
  const video = (row: T): string => row.path ?? row.url.trim()
  const went = new Map(sent.map((row) => [row.key, video(row)]))
  return rows.flatMap((row) => {
    if (video(row) === '') return []
    if (went.get(row.key) !== video(row)) return [row]
    const error = refused.get(video(row))
    return error === undefined ? [] : [{ ...row, error }]
  })
}
