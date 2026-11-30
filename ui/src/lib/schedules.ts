// Schedules: the chores and the owner's own timed runs, fired by NOVA's runner.

export type Schedule = {
  id: string
  label: string
  skill: string | null
  prompt: string
  cron: string | null
  run_at: string | null
  backend: string
  model: string | null
  enabled: number
  source: 'chore' | 'custom'
  last_run_at: string | null
  last_run_id: string | null
  last_status: string | null
  next_run_at: string | null
}
export type NewSchedule = {
  prompt?: string
  skill?: string | null
  cron?: string | null
  run_at?: string | null
  backend?: string
  model?: string | null
}

async function call<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const data = response.status === 204 ? {} : await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(data.error ?? `NOVA's core answered ${response.status}.`)
  return data as T
}

export const schedulesApi = {
  list: () => call<{ schedules: Schedule[] }>('/api/schedules'),
  add: (body: NewSchedule) => call<Schedule>('/api/schedules', 'POST', body),
  run: (id: string) => call<{ id: string }>(`/api/schedules/${encodeURIComponent(id)}/run`, 'POST', {}),
  pause: (id: string) => call<Schedule>(`/api/schedules/${encodeURIComponent(id)}/pause`, 'POST', {}),
  resume: (id: string) => call<Schedule>(`/api/schedules/${encodeURIComponent(id)}/resume`, 'POST', {}),
  remove: (id: string) => call<object>(`/api/schedules/${encodeURIComponent(id)}`, 'DELETE'),
}

const DAYS: Record<string, string> = {
  '0': 'Sundays', sun: 'Sundays', '1': 'Mondays', mon: 'Mondays', '2': 'Tuesdays', tue: 'Tuesdays',
  '3': 'Wednesdays', wed: 'Wednesdays', '4': 'Thursdays', thu: 'Thursdays', '5': 'Fridays', fri: 'Fridays',
  '6': 'Saturdays', sat: 'Saturdays', '7': 'Sundays', '1-5': 'weekdays', 'mon-fri': 'weekdays',
}
const ordinal = (n: number) => `${n}${n % 10 === 1 && n !== 11 ? 'st' : n % 10 === 2 && n !== 12 ? 'nd' : n % 10 === 3 && n !== 13 ? 'rd' : 'th'}`
const NUMBER = /^\d+$/

/** The common cron shapes in plain words; anything else is shown as written. */
export function describeCron(cron: string): string {
  const parts = cron.trim().split(/\s+/)
  if (parts.length !== 5) return cron
  const [minute, hour, day, month, weekday] = parts
  const within = (field: string, max: number, min = 0) => !NUMBER.test(field) || (Number(field) >= min && Number(field) <= max)
  if (!within(minute, 59) || !within(hour, 23) || !within(day, 31, 1)) return cron
  const time = NUMBER.test(minute) && NUMBER.test(hour) ? `${hour.padStart(2, '0')}:${minute.padStart(2, '0')}` : null
  if (month !== '*') return cron
  if (minute.startsWith('*/') && hour === '*' && day === '*' && weekday === '*') return `every ${minute.slice(2)} minutes`
  if (NUMBER.test(minute) && hour === '*' && day === '*' && weekday === '*') return 'every hour'
  if (NUMBER.test(minute) && hour.startsWith('*/') && day === '*' && weekday === '*') return `every ${hour.slice(2)} hours`
  if (!time) return cron
  if (day === '*' && weekday === '*') return `every day at ${time}`
  if (day === '*' && DAYS[weekday.toLowerCase()]) return `${DAYS[weekday.toLowerCase()]} at ${time}`
  if (NUMBER.test(day) && weekday === '*') return `on the ${ordinal(Number(day))} of each month at ${time}`
  return cron
}

/** "in 3 h", "in 2 days", "5 min ago" from an ISO time. */
export function relative(iso: string | null, now = Date.now()): string {
  if (!iso) return '–'
  const ms = new Date(iso).getTime() - now
  if (Number.isNaN(ms)) return iso
  const past = ms < 0
  const m = Math.abs(ms) / 60000
  const text = m < 1 ? 'a moment' : m < 60 ? `${Math.round(m)} min` : m < 48 * 60 ? `${Math.round(m / 60)} h` : `${Math.round(m / 1440)} days`
  return past ? `${text} ago` : `in ${text}`
}
