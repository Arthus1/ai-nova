import { useEffect, useRef, useState } from 'react'
import type { BrainInfo, BrainOption } from '../lib/api'
import { ringState } from '../lib/ring'
import type { Phase } from '../lib/state'
import { ReactorRing } from './ReactorRing'

type Props = {
  phase: Phase
  activeRuns: number
  brain: BrainInfo | null
  brainError: string | null
  onSwitch(id: string): void
}

const PLACE: Record<string, string> = {
  local: 'on this machine',
  network: 'on your network',
  cloud: 'in the cloud',
}

function trouble(brain: BrainInfo): string | null {
  if (brain.provider === 'claude') {
    return brain.reachable ? null : 'The Claude Code CLI was not found on this machine.'
  }
  if (brain.provider === 'llamacpp') {
    if (!brain.reachable) return 'The llama.cpp server is not answering. Start it, then ask again.'
    return brain.present ? null : 'The llama.cpp server does not serve this model.'
  }
  if (!brain.reachable) return 'Ollama is not answering. Start it, then ask again.'
  if (!brain.present) return `This model is not installed. Run: ollama pull ${brain.model}`
  return null
}

export function StateLine({ phase, activeRuns, brain, brainError, onSwitch }: Props) {
  const [open, setOpen] = useState(false)
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const close = (event: MouseEvent | KeyboardEvent) => {
      if (event instanceof KeyboardEvent ? event.key === 'Escape' : !box.current?.contains(event.target as Node)) {
        setOpen(false)
      }
    }
    document.addEventListener('mousedown', close)
    document.addEventListener('keydown', close)
    return () => {
      document.removeEventListener('mousedown', close)
      document.removeEventListener('keydown', close)
    }
  }, [open])

  const here = brain?.options.filter((o) => o.where !== 'cloud') ?? []
  const cloud = brain?.options.filter((o) => o.where === 'cloud') ?? []
  const warning = brainError ?? (brain ? trouble(brain) : null)

  const row = (option: BrainOption) => (
    <li key={option.id}>
      <button
        type="button"
        role="menuitemradio"
        aria-checked={option.id === brain?.live}
        className="brain-option"
        onClick={() => {
          setOpen(false)
          if (option.id !== brain?.live) onSwitch(option.id)
        }}
      >
        <span className="data">{option.model}</span>
        {option.id === brain?.live && <span className="brain-live">live</span>}
      </button>
    </li>
  )

  return (
    <section className="state" aria-label="State and brain">
      <div className="state-ring" role="status">
        <ReactorRing {...ringState(phase, activeRuns)} size="small" />
      </div>

      <div className="brain" ref={box}>
        <button
          type="button"
          className="brain-button"
          data-where={brain?.where ?? 'local'}
          aria-haspopup="menu"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          <span className="brain-model data">{brain ? brain.model : 'no brain yet'}</span>
          <span className="brain-place">{brain ? PLACE[brain.where] : 'the core is not answering'}</span>
          <span className="brain-change">Change</span>
        </button>

        {open && brain && (
          <div className="brain-menu" role="menu" aria-label="Choose a brain">
            {here.length > 0 && (
              <>
                <p className="brain-menu-title">On this machine, through Ollama</p>
                <ul>{here.map(row)}</ul>
              </>
            )}
            {cloud.length > 0 && (
              <>
                <p className="brain-menu-title">In the cloud, through Claude</p>
                <ul>{cloud.map(row)}</ul>
                <p className="brain-menu-note">
                  A cloud brain sends your question and the matching note passages to Anthropic. It
                  stays on until you switch back or NOVA restarts.
                </p>
              </>
            )}
            {brain.options.length === 0 && (
              <p className="brain-menu-note">
                No brain is available: Ollama is not answering and the Claude Code CLI was not found.
              </p>
            )}
          </div>
        )}
      </div>

      {warning && <p className="state-warning">{warning}</p>}
    </section>
  )
}
