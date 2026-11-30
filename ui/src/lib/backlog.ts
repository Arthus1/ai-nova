// The Backlog room: the vault's Backlog.md through /api/backlog (every edit carries the version read).

export type BacklogItem = {
  index: number; text: string; notes: string | null; done: boolean; jira: string | null; category: string
}
export type Backlog = { items: BacklogItem[]; categories: string[]; default: string; version: string; file: string }

/** The core's refusal; 409 means Backlog.md changed in Obsidian since it was read. */
export class BacklogError extends Error {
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
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw new BacklogError(data.error ?? `NOVA's core answered ${response.status}.`, response.status)
  return data as T
}

export const backlogApi = {
  get: () => request<Backlog>('GET', '/api/backlog'),
  add: (version: string, text: string, category: string, notes: string) =>
    request<Backlog>('POST', '/api/backlog', { version, text, category, notes }),
  update: (version: string, index: number, patch: Partial<Pick<BacklogItem, 'done' | 'text' | 'notes' | 'category'>>) =>
    request<Backlog>('PATCH', '/api/backlog', { version, index, ...patch }),
  remove: (version: string, index: number) => request<Backlog>('DELETE', '/api/backlog', { version, index }),
  move: (version: string, index: number, direction: 'up' | 'down' | 'top' | 'to', position?: number) =>
    request<Backlog>('POST', '/api/backlog/move', { version, index, direction, position }),
  addCategory: (name: string) => request<Backlog>('POST', '/api/backlog/categories', { name }),
  removeCategory: (name: string) => request<Backlog>('DELETE', '/api/backlog/categories', { name }),
  today: (index: number) => request<{ note: string; skipped: boolean }>('POST', '/api/backlog/today', { index }),
}

export function shown(items: BacklogItem[], category: string | null, showDone: boolean): BacklogItem[] {
  return items.filter((i) => (showDone || !i.done) && (category === null || i.category === category))
}

/** What a run started from an item is asked to do. */
export function runPrompt(item: BacklogItem): string {
  let prompt = item.text
  if (item.notes?.trim()) prompt += `\n\nNotes:\n${item.notes.trim()}`
  if (item.jira) prompt += `\n\nRelated Jira: ${item.jira}`
  return prompt
}
