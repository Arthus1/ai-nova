import { PHASE_WORDS, type Phase } from './state'

export type RingState = 'idle' | 'thinking' | 'answering' | 'working' | 'error'
export const RING_SEGMENTS = 10

/** What the Reactor ring shows: the chat's phase first, otherwise whether runs are working. */
export function ringState(phase: Phase, activeRuns: number): { state: RingState; lit: number; word: string } {
  const lit = Math.min(Math.max(activeRuns, 0), RING_SEGMENTS)
  if (phase === 'error') return { state: 'error', lit, word: PHASE_WORDS.error }
  if (phase === 'answering') return { state: 'answering', lit, word: PHASE_WORDS.answering }
  if (phase !== 'idle') return { state: 'thinking', lit, word: phase === 'waking' ? PHASE_WORDS.waking : PHASE_WORDS.thinking }
  if (activeRuns > 0) return { state: 'working', lit, word: `Working on ${activeRuns} ${activeRuns === 1 ? 'run' : 'runs'}` }
  return { state: 'idle', lit: 0, word: PHASE_WORDS.idle }
}
