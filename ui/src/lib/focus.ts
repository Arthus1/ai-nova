// The one rule for when an answer may move the camera.

export type Focus =
  | { mode: 'none' }
  | { mode: 'fly'; target: string; lit: string[] }
  | { mode: 'cluster'; lit: string[] }

// Up to this many sources, flying to the best one is honest. Beyond it, the answer
// came from a neighbourhood, and flying to one arbitrary note would misstate that.
const FLY_LIMIT = 3

export function decideFocus(route: string, sourceIds: string[]): Focus {
  if (route !== 'chat' || sourceIds.length === 0) return { mode: 'none' }
  if (sourceIds.length <= FLY_LIMIT) {
    return { mode: 'fly', target: sourceIds[0], lit: sourceIds }
  }
  return { mode: 'cluster', lit: sourceIds }
}
