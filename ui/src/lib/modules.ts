// The optional modules (Home, Kitchen): GET /api/brain says which are on. A room of a module that is off is not
// shown, and a link or saved room that points at one opens the Overview.
export type Modules = { home: boolean; kitchen: boolean }

/** Before the core has answered: nothing is hidden. */
export const ALL_MODULES: Modules = { home: true, kitchen: true }

export function roomOn(room: string, modules: Modules): boolean {
  return room === 'home' ? modules.home : room === 'kitchen' ? modules.kitchen : true
}

export function visibleRoom<R extends string>(room: R, modules: Modules): R | 'overview' {
  return roomOn(room, modules) ? room : 'overview'
}
