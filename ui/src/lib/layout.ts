// The Overview's card order: chosen in Arrange mode, kept in this browser.

const KEY = 'nova.overviewLayout'
type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>

function defaultStore(): Store | undefined {
  try {
    return window.localStorage
  } catch {
    return undefined
  }
}

/** The saved order for known cards; a card added since goes to its default place, a removed one is dropped. */
export function arrange(defaults: string[], saved: string[]): string[] {
  const known = saved.filter((id, i) => defaults.includes(id) && saved.indexOf(id) === i)
  const order = [...known]
  defaults.forEach((id, i) => {
    if (order.includes(id)) return
    // after the default card that comes just before it, if that one is placed
    const before = defaults.slice(0, i).reverse().find((d) => order.includes(d))
    order.splice(before === undefined ? 0 : order.indexOf(before) + 1, 0, id)
  })
  return order
}

export function move(order: string[], id: string, step: -1 | 1): string[] {
  const i = order.indexOf(id)
  const j = i + step
  if (i < 0 || j < 0 || j >= order.length) return order
  const next = [...order]
  ;[next[i], next[j]] = [next[j], next[i]]
  return next
}

/** Move `id` in front of `before` (null: to the end). */
export function moveBefore(order: string[], id: string, before: string | null): string[] {
  if (id === before || !order.includes(id)) return order
  const rest = order.filter((x) => x !== id)
  const at = before === null ? rest.length : rest.indexOf(before)
  rest.splice(at < 0 ? rest.length : at, 0, id)
  return rest
}

export function loadLayout(store: Store | undefined = defaultStore()): string[] {
  try {
    const parsed = JSON.parse(store?.getItem(KEY) ?? '[]')
    return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === 'string') : []
  } catch {
    return []
  }
}

/** null forgets the saved order (Reset). */
export function saveLayout(order: string[] | null, store: Store | undefined = defaultStore()): void {
  try {
    if (order === null) store?.removeItem(KEY)
    else store?.setItem(KEY, JSON.stringify(order))
  } catch {
    // blocked storage: the order lasts until reload
  }
}
