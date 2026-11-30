// Skills: NOVA's skills API (the skills, plugins, drafts, trust, usage, scan).

export type Skill = {
  id: string
  name: string
  description: string
  domain: string
  source: 'user' | 'plugin' | 'bundled'
  plugin?: string
  pluginSynced?: boolean
  path: string
  status: 'active' | 'inactive' | 'archived' | 'draft'
  securityVerdict?: 'safe' | 'caution' | 'dangerous'
  securityFindings?: number
  quarantined?: boolean
}
export type Finding = { patternId: string; severity: string; category: string; line: number; match: string; description: string }
export type Usage = { use_count: number; patch_count: number; last_used_at: string | null; pinned: number }
export type SkillDetail = {
  skill: Skill; text: string; findings: Finding[]; summary: string; usage: Usage
  trustKey: string; trusted: boolean; linkedTo: string | null
}
export type Draft = { name: string; domain: string; description: string; path: string; body: string; truncated: boolean }
export type Plugin = {
  key: string; name: string; version: string; origin: 'installed' | 'synced'; description: string; dir: string
  enabled: boolean; skills: string[]; commands: string[]; agents: string[]; hasHooks: boolean; hasMcp: boolean
}
export type ScanAll = {
  counts: { total: number; dangerous: number; caution: number; safe: number }
  results: { skillId: string; name: string; source: string; verdict: string; findingCount: number; summary: string }[]
}
export type Filter = { text?: string; status?: string; source?: string; verdict?: string }
export type Action = 'active' | 'inactive' | 'archived' | 'approve' | 'delete' | 'trust'

const stateOf = (s: Skill) => (s.quarantined ? 'quarantined' : s.status)

export function filterSkills(all: Skill[], f: Filter): Skill[] {
  const needle = f.text?.trim().toLowerCase() ?? ''
  return all.filter(
    (s) =>
      (!needle || `${s.name} ${s.id} ${s.description} ${s.domain}`.toLowerCase().includes(needle)) &&
      (!f.status || stateOf(s) === f.status) &&
      (!f.source || s.source === f.source) &&
      (!f.verdict || s.securityVerdict === f.verdict),
  )
}

/**
 * The buttons a skill gets in its state. Plugin skills switch their whole plugin; synced ones none.
 * A dangerous skill not trusted yet can be trusted. A linked skill (its folder links elsewhere) only
 * moves its link: active/inactive and approve would have to change the real file, so they are not offered.
 */
export function actionsFor(s: Skill, opts: { trusted?: boolean; linked?: boolean } = {}): Action[] {
  const trust: Action[] = s.securityVerdict === 'dangerous' && opts.trusted === false ? ['trust'] : []
  if (s.source === 'plugin') return [...(s.pluginSynced ? [] : [s.status === 'archived' ? 'active' : 'archived'] as Action[]), ...trust]
  if (s.quarantined) return ['trust', 'delete']
  if (s.status === 'archived') return ['active', 'delete']
  if (opts.linked) return ['archived', ...trust]
  if (s.status === 'draft') return ['approve', 'archived', ...trust]
  return [s.status === 'inactive' ? 'active' : 'inactive', 'archived', ...trust]
}

async function call<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok || data.success === false) throw new Error(data.error ?? `NOVA's core answered ${response.status}.`)
  return data as T
}

export const skillsApi = {
  list: () => call<Skill[]>('/api/skills'),
  detail: (id: string) => call<SkillDetail>(`/api/skills/detail?id=${encodeURIComponent(id)}`),
  drafts: () => call<{ candidates: Draft[] }>('/api/skills/candidates'),
  plugins: () => call<{ plugins: Plugin[] }>('/api/plugins'),
  scanAll: () => call<ScanAll>('/api/skills/scan', 'POST', {}),
  transition: (path: string, status: 'active' | 'inactive' | 'archived') =>
    call<object>('/api/skills/transition', 'POST', { skill_path: path, status }),
  remove: (path: string) => call<object>('/api/skills/delete', 'DELETE', { skill_path: path }),
  approve: (name: string, path: string) =>
    call<object>(`/api/skills/candidates/${encodeURIComponent(name)}/approve`, 'POST', { skill_path: path }),
  reject: (path: string, reason: string) => call<object>('/api/skills/candidates', 'DELETE', { skill_path: path, reason }),
  trust: (key: string) => call<object>('/api/skills/trust', 'POST', { skillKey: key, action: 'trust' }),
}
