// Types and calls for the core's JSON API.

import type { Modules } from './modules'

export type NodeKind = 'note' | 'fact' | 'skill' | 'hub'
export type GraphNode = { id: string; kind: NodeKind; group: string; title: string; degree: number }
export type GraphLink = { source: string; target: string }
export type Graph = {
  nodes: GraphNode[]
  links: GraphLink[]
  counts: Record<string, number>
  /** Notes outside AI Brain: searchable with the Whole vault switch, never drawn. */
  vault?: { notes: number; excluded: string[] }
}
export type Neighbour = { id: string; title: string; kind: string; open_url?: string | null }
export type NodeDetail = GraphNode & {
  excerpt: string
  /** The whole indexed note. The excerpt is the short passage used in search. */
  body?: string
  path: string | null
  open_url: string | null
  neighbours: Neighbour[]
}

export type BrainOption = { id: string; provider: 'ollama' | 'claude'; model: string; where: Where }
export type Where = 'local' | 'network' | 'cloud'
export type BrainInfo = {
  live: string
  provider: 'ollama' | 'claude'
  model: string
  where: Where
  reachable: boolean
  present: boolean
  loaded: boolean
  options: BrainOption[]
  /** which optional modules are on (older cores leave it out: all on) */
  modules?: Modules
}

export type Timings = {
  retrieve_ms: number
  first_token_ms: number
  total_ms: number
  prompt_tokens: number
  output_tokens: number
  model: string | null
  trimmed: number
}

/** source: who started it, you or check (preflight's test questions) */
export type ConversationSummary = { id: string; title: string; updated_at: string; turns: number; source?: 'you' | 'check' }
export type ConversationCleanup = { deleted: number; would_delete?: number; kept: { id: string; why: string }[]; ids: string[] }
export type Turn = {
  id: number
  route: string
  question: string
  answer: string
  sources: Neighbour[]
  timings: Timings
  model: string | null
  status: 'ok' | 'error' | 'cancelled'
  created_at: string
}
export type ConversationDetail = { id: string; title: string; updated_at: string; turns: Turn[] }

async function call<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: body === undefined ? undefined : { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!response.ok) {
    let message = `NOVA's core answered ${response.status}.`
    try {
      message = (await response.json()).error ?? message
    } catch {
      /* keep the status message */
    }
    throw new Error(message)
  }
  return response.json() as Promise<T>
}

export const api = {
  graph: (scope: 'brain' | 'vault' = 'brain') => call<Graph>(`/api/graph?scope=${scope}`),
  node: (id: string) => call<NodeDetail>(`/api/node?id=${encodeURIComponent(id)}`),
  brain: () => call<BrainInfo>('/api/brain'),
  chatScope: () => call<{ scope: 'brain' | 'vault' }>('/api/chat/scope'),
  saveChatScope: (scope: 'brain' | 'vault') => call<{ scope: 'brain' | 'vault' }>('/api/chat/scope', { scope }),
  switchBrain: (id: string) => call<BrainInfo>('/api/brain', { id }),
  loadBrain: () => call<BrainInfo>('/api/brain/load', {}),
  conversations: () => call<ConversationSummary[]>('/api/conversations'),
  conversation: (id: string) => call<ConversationDetail>(`/api/conversations/${encodeURIComponent(id)}`),
  deleteConversations: (body: { scope: 'automated' | 'all' } | { ids: string[] }, dryRun = false) =>
    call<ConversationCleanup>('/api/conversations/delete', { ...body, dry_run: dryRun }),
}
