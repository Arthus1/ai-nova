// The Overview's System section (GET /api/system): the machine, NOVA's services, chores, skills, Jev today.

export type Reason = { level: 'warn' | 'error'; text: string }
export type Verdict = { status: 'ok' | 'warn' | 'error'; reasons: Reason[] }
export type Unit = { state: string; since: string | null; restarts: number | null }
export type ChoreItem = {
  id: string; label: string; enabled: boolean; next_run_at: string | null; last_run_at: string | null
  last_status: string | null; cron: string | null
}
export type SystemStatus = {
  generated_at: string
  verdict: Verdict
  host: {
    hostname: string; uptime_s: number; cpus: number; load: number[]
    mem: { total: number; used: number; used_pct: number }
    disk: { mount: string; total: number; used: number; free: number; used_pct: number }
  }
  services: {
    core: Unit
    runner: Unit & {
      heartbeat_age_s: number | null; slots_in_use: number; max_parallel: number | null; draining: boolean
      backends: Record<string, boolean>; models: number
    }
  }
  schedules: { total: number; enabled: number; next: ChoreItem | null; failing: ChoreItem[]; items: ChoreItem[] }
  skills: { total: number; active: number; inactive: number; archived: number; quarantined: number; findings: number; dangerous: number }
  jev: { decisions: number; gate_checks: number; blocks: number; asked: number; median_ms: number | null }
  memory: { used: number; budget: number; facts: number }
}

export function uptime(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  if (s < 60) return `${s} s`
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60)
  if (d) return `${d} d ${h} h`
  if (h) return `${h} h ${m} min`
  return `${m} min`
}

export function bytes(n: number): string {
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let v = n, i = 0
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++ }
  return i === 0 ? `${v} B` : `${v.toFixed(1)} ${units[i]}`
}

export function untilText(iso: string | null, now: Date = new Date()): string {
  if (!iso) return '—'
  const s = (new Date(iso).getTime() - now.getTime()) / 1000
  if (s <= 0) return 'due now'
  if (s < 60) return 'in under a minute'
  return `in ${uptime(s)}`
}

export function verdictTitle(v: Verdict): string {
  if (v.status === 'ok') return 'All good'
  const errors = v.reasons.filter((r) => r.level === 'error').length
  const warns = v.reasons.length - errors
  const look = (n: number) => `${n} ${n === 1 ? 'thing' : 'things'}`
  if (!errors) return `${look(warns)} ${warns === 1 ? 'needs' : 'need'} a look`
  const problems = `${errors} ${errors === 1 ? 'problem' : 'problems'}`
  return warns ? `${problems}, ${look(warns)} to look at` : problems
}
