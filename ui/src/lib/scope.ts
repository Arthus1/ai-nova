// What the chat searches: AI Brain (the graph, memory, skills) or the whole vault.
import type { ChatMode } from './sse'

export type Scope = 'brain' | 'vault'

/** A note outside the graph has no node to take a title from: use its file name. */
export function vaultTitle(id: string): string {
  const path = id.replace(/^note:/, '')
  return (path.split('/').pop() ?? path).replace(/\.md$/, '')
}

export function scopeWarning(scope: Scope, where: string | undefined): string | null {
  return scope === 'vault' && where === 'cloud'
    ? 'Whole vault on Claude: passages from any of your notes leave this machine.'
    : null
}

/** `skill`: only for Start on a meal proposal, which shows the skill the run gets. */
export function chatBody(
  text: string, conversationId: string | null, mode: ChatMode, scope: Scope, skill?: string | null,
) {
  return {
    text, conversation_id: conversationId, run: mode === 'run', answer: mode === 'answer', scope,
    ...(skill ? { skill } : {}),
  }
}
