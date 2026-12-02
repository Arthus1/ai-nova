// The width of a page's list (Runs, Conversations), dragged by the owner and kept in this browser.

export const LIST_MIN = 240
export const LIST_DEFAULT = 352

export const OPEN_MIN = 380 // what is open beside the list never gets narrower than this

/** Keep the list between LIST_MIN and 70% of the room, leaving OPEN_MIN for what is open beside it. */
export function clampListWidth(px: number, room: number): number {
  const max = Math.max(LIST_MIN, Math.round(Math.min(room * 0.7, room - OPEN_MIN)))
  return Math.round(Math.min(Math.max(px, LIST_MIN), max))
}

export function loadListWidth(key: string): number | null {
  try {
    const n = Number(window.localStorage.getItem(key))
    return Number.isFinite(n) && n > 0 ? n : null
  } catch {
    return null
  }
}

export function saveListWidth(key: string, px: number | null): void {
  try {
    if (px === null) window.localStorage.removeItem(key)
    else window.localStorage.setItem(key, String(px))
  } catch {
    // private window or blocked storage: the width just isn't remembered
  }
}
