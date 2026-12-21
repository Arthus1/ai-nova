// Projects: several git repos changed together by one run (GET/POST /api/projects, /api/changes/*).

export type Repo = { path: string; name: string; role: string; base: string; test: string; setup: string }
export type Project = { id: string; name: string; notes: string; repos: Repo[] }
export type TestResult = { code: number; tail: string; at: string }
export type ChangeRepo = {
  name: string; role: string; base: string; ahead: number
  files: { path: string; added: number; removed: number }[]
  test: TestResult | null; has_test: boolean
  /** per run id: the files that one message changed (recorded since the diff review; absent on an older core) */
  turns?: Record<string, { path: string; added: number; removed: number }[]>
}
export type ChangeStatus = {
  id: string; project: string; state: 'open' | 'merged' | 'discarded'; in_place: boolean; repos: ChangeRepo[]
}

/** The core's refusal, with its HTTP status (412 means "tests failed, merge anyway?"). */
export class ProjectsError extends Error {
  constructor(message: string, readonly status: number) {
    super(message)
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (response.status === 204) return undefined as T
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw new ProjectsError(data.error ?? `NOVA's core answered ${response.status}.`, response.status)
  return data as T
}

export const projectsApi = {
  list: () => request<Project[]>('GET', '/api/projects'),
  save: (p: Omit<Project, 'id'>, id?: string) =>
    id ? request<Project>('PUT', `/api/projects/${id}`, p) : request<Project>('POST', '/api/projects', p),
  remove: (id: string) => request<void>('DELETE', `/api/projects/${id}`),
  change: (id: string) => request<ChangeStatus>('GET', `/api/changes/${id}`),
  /** the repo's whole diff, or with `run` only what that one message changed */
  diff: (id: string, repo: string, run?: string) =>
    request<{ text: string; cut: boolean }>('GET', `/api/changes/${id}/diff?repo=${encodeURIComponent(repo)}${run ? `&run=${encodeURIComponent(run)}` : ''}`),
  merge: (id: string, anyway: boolean) => request<{ merged: string[] }>('POST', `/api/changes/${id}/merge`, { anyway }),
  discard: (id: string) => request<{ state: string }>('POST', `/api/changes/${id}/discard`, {}),
}

export const emptyRepo = (): Repo => ({ path: '', name: '', role: '', base: '', test: '', setup: '' })

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`

/** "2 repos changed, 5 files, tests passed" / "… tests failed in api" / "no changes yet" / "merged" */
export function changeSummary(status: ChangeStatus): string {
  if (status.state !== 'open') return status.state
  if (status.in_place) return 'worked in your checkouts, in place'
  const changed = status.repos.filter((r) => r.ahead > 0)
  if (!changed.length) return 'no changes yet'
  const files = changed.reduce((n, r) => n + r.files.length, 0)
  const parts = [`${plural(changed.length, 'repo')} changed`, plural(files, 'file')]
  const tested = status.repos.filter((r) => r.test)
  const failed = tested.filter((r) => r.test!.code !== 0).map((r) => r.name)
  if (failed.length) parts.push(`tests failed in ${failed.join(', ')}`)
  else if (tested.length) parts.push('tests passed')
  return parts.join(', ')
}
