// What the Brain room knows about the turn in progress.

import type { Timings } from './api'
import type { NovaEvent } from './sse'

export type Phase = 'idle' | 'waking' | 'finding' | 'thinking' | 'answering' | 'error'

export const PHASE_WORDS: Record<Phase, string> = {
  idle: 'Idle',
  waking: 'Waking the brain',
  finding: 'Finding notes',
  thinking: 'Thinking',
  answering: 'Answering',
  error: 'Stopped on an error',
}

export type SourceNote = { id: string; title: string; open_url: string | null }

export type TurnState = {
  phase: Phase
  question: string
  answer: string
  route: string | null
  sources: string[]
  /** Notes the answer came from, with the link that opens each file in Obsidian. */
  sourceNotes: SourceNote[]
  timings: Timings | null
  error: string | null
  receipt: { kind: string; id: string; backend?: string } | null
  /** `note` and `bypass`: why a meal request became a run proposal, and how to chat instead.
   *  `kind` and `text`: a command the core read back (run, schedule, home) and keeps until a yes or no */
  confirm: { prompt: string; skill: string | null; note?: string; bypass?: string; kind?: string; text?: string } | null
  stopped: boolean
}

export const initialTurn: TurnState = {
  phase: 'idle',
  question: '',
  answer: '',
  route: null,
  sources: [],
  sourceNotes: [],
  timings: null,
  error: null,
  receipt: null,
  confirm: null,
  stopped: false,
}

export type Action =
  | { type: 'send'; question: string }
  | { type: 'event'; name: NovaEvent['name']; data: any }
  | { type: 'stopped' }
  | { type: 'waking' }
  | { type: 'awake' }

export function reduce(state: TurnState, action: Action): TurnState {
  switch (action.type) {
    case 'send':
      // the last turn's timings stay on screen until the new ones arrive
      return { ...initialTurn, phase: 'finding', question: action.question, timings: state.timings }
    case 'stopped':
      return { ...state, phase: 'idle', stopped: true }
    case 'waking':
      return state.phase === 'idle' ? { ...state, phase: 'waking' } : state
    case 'awake':
      return state.phase === 'waking' ? { ...state, phase: 'idle' } : state
    case 'event':
      switch (action.name) {
        case 'route':
          return { ...state, phase: 'thinking', route: action.data.route }
        case 'sources':
          return {
            ...state,
            sources: action.data.ids,
            sourceNotes: Array.isArray(action.data.notes) ? action.data.notes : [],
          }
        case 'token':
          return { ...state, phase: 'answering', answer: state.answer + action.data.text }
        case 'receipt':
          return {
            ...state,
            receipt: { kind: action.data.kind, id: action.data.id, ...(action.data.backend ? { backend: action.data.backend } : {}) },
          }
        case 'confirm':
          return {
            ...state,
            phase: 'idle',
            confirm: {
              prompt: action.data.prompt,
              skill: action.data.skill,
              ...(action.data.note ? { note: action.data.note } : {}),
              ...(action.data.bypass ? { bypass: action.data.bypass } : {}),
              ...(action.data.kind ? { kind: action.data.kind, text: action.data.text } : {}),
            },
          }
        case 'done':
          // a started run has no answer timings: the last ones stay on screen
          return { ...state, phase: 'idle', timings: 'total_ms' in action.data ? action.data : state.timings }
        case 'error':
          return { ...state, phase: 'error', error: action.data.message }
        default:
          return state
      }
  }
}
