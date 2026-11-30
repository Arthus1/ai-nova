// Connections: is everything NOVA depends on alive (GET /api/connections).

export type State = 'ok' | 'warn' | 'down' | 'off'
export type Connection = {
  id: string; group: string; name: string; state: State; detail: string; ms: number; checked_at: number
}
export type Checked = { checked_at: number; connections: Connection[] }

export const GROUPS = ['Brains', 'Services', 'Integrations', 'Agent tools']
export const STATE_WORD: Record<State, string> = { ok: 'OK', warn: 'Needs a look', down: 'Down', off: 'Off' }

/** Groups in a fixed order; within a group, the order the core sent. */
export function grouped(list: Connection[]): [string, Connection[]][] {
  const known = GROUPS.map((g) => [g, list.filter((c) => c.group === g)] as [string, Connection[]])
  const other = list.filter((c) => !GROUPS.includes(c.group))
  return [...known, ...(other.length ? [['Other', other] as [string, Connection[]]] : [])].filter(([, l]) => l.length)
}

/** "All 16 answer" or "1 down · 2 need a look · 13 OK" (off on purpose is not a problem). */
export function summary(list: Connection[]): string {
  const count = (s: State) => list.filter((c) => c.state === s).length
  const down = count('down')
  const warn = count('warn')
  if (!down && !warn) return `All ${list.length - count('off')} answer${count('off') ? `, ${count('off')} off` : ''}`
  return [down && `${down} down`, warn && `${warn} need${warn === 1 ? 's' : ''} a look`, `${count('ok')} OK`]
    .filter(Boolean).join(' · ')
}

/** "just now", "40 s ago", "3 min ago" */
export function ago(at: number, now: number): string {
  const s = Math.max(0, Math.round(now - at))
  if (s < 5) return 'just now'
  if (s < 90) return `${s} s ago`
  return `${Math.round(s / 60)} min ago`
}

export async function fetchConnections(fresh = false): Promise<Checked> {
  const response = await fetch(`/api/connections${fresh ? '?fresh=1' : ''}`)
  if (!response.ok) throw new Error(`NOVA's core answered ${response.status}.`)
  return response.json()
}

/** The one-line verdict: "Everything answers.", "Tuya cloud is down.", "3 things need you." */
export function headline(list: Connection[]): string {
  const problems = list.filter((c) => c.state === 'down' || c.state === 'warn')
  if (list.length === 0) return 'Checking what NOVA depends on…'
  if (problems.length === 0) return 'Everything answers.'
  if (problems.length === 1) {
    const [c] = problems
    return c.state === 'down' ? `${c.name} is down.` : `${c.name} needs a look.`
  }
  return `${problems.length} things need you.`
}

/** The connection to show first: the worst problem, or nothing when all is well. */
export function firstProblem(list: Connection[]): Connection | null {
  return list.find((c) => c.state === 'down') ?? list.find((c) => c.state === 'warn') ?? null
}
