import type { ReactNode } from 'react'
import type { GraphNode, Timings } from '../lib/api'
import { KIND_WORDS, type ColorOf } from '../lib/palette'
import { vaultTitle } from '../lib/scope'

export type Only = { kind: string; group: string | null } | null

type LegendProps = {
  nodes: GraphNode[]
  colorOf: ColorOf
  only: Only
  onOnly(only: Only): void
}

const KIND_TITLES: Record<string, string> = { note: 'Notes', fact: 'Facts', skill: 'Skills' }
const ROWS_SHOWN = 6

/** Real counts of what is in the brain. Clicking a row dims everything else. */
export function Legend({ nodes, colorOf, only, onOnly }: LegendProps) {
  const kinds = ['note', 'fact', 'skill'].map((kind) => {
    const groups = new Map<string, number>()
    for (const node of nodes) {
      if (node.kind === kind) groups.set(node.group, (groups.get(node.group) ?? 0) + 1)
    }
    const rows = [...groups.entries()].sort((a, b) => b[1] - a[1])
    return { kind, rows, total: rows.reduce((sum, [, n]) => sum + n, 0) }
  })
  const same = (kind: string, group: string | null) => only?.kind === kind && only.group === group
  const toggle = (kind: string, group: string | null) => onOnly(same(kind, group) ? null : { kind, group })

  return (
    <section className="rail-section" aria-label="What is in the brain">
      <h2>In the brain</h2>
      {kinds.map(({ kind, rows, total }) => (
        <div key={kind} className="legend-kind">
          <button
            type="button"
            className="legend-row legend-head"
            aria-pressed={same(kind, null)}
            onClick={() => toggle(kind, null)}
          >
            <span>{KIND_TITLES[kind]}</span>
            <span className="data">{total}</span>
          </button>
          {/* skills share one colour, so their domains would add rows without adding meaning */}
          {kind !== 'skill' &&
            rows.slice(0, ROWS_SHOWN).map(([group, count]) => (
              <button
                key={group}
                type="button"
                className="legend-row"
                aria-pressed={same(kind, group)}
                onClick={() => toggle(kind, group)}
              >
                <span className="legend-dot" style={{ background: colorOf({ kind: kind as any, group }) }} />
                <span className="legend-name">{group}</span>
                <span className="data">{count}</span>
              </button>
            ))}
          {kind !== 'skill' && rows.length > ROWS_SHOWN && (
            <p className="legend-more">and {rows.length - ROWS_SHOWN} smaller groups</p>
          )}
        </div>
      ))}
    </section>
  )
}

const seconds = (ms: number) => `${(ms / 1000).toFixed(1)} s`

export function LastTurn({ timings }: { timings: Timings | null }) {
  return (
    <section className="rail-section" aria-label="Timing of the last turn">
      <h2>Last turn</h2>
      {timings ? (
        <dl className="timings">
          <dt>Finding notes</dt>
          <dd className="data">{timings.retrieve_ms} ms</dd>
          <dt>First word</dt>
          <dd className="data">{seconds(timings.first_token_ms)}</dd>
          <dt>Whole answer</dt>
          <dd className="data">{seconds(timings.total_ms)}</dd>
          <dt>Prompt size</dt>
          <dd className="data">{timings.prompt_tokens} tokens</dd>
          {timings.model && (
            <>
              <dt>Answered by</dt>
              <dd className="data">{timings.model}</dd>
            </>
          )}
          {timings.trimmed > 0 && (
            <>
              <dt>Left out to fit</dt>
              <dd className="data">
                {timings.trimmed} {timings.trimmed === 1 ? 'note' : 'notes'}
              </dd>
            </>
          )}
        </dl>
      ) : (
        <p className="rail-empty">Ask something and the real timings appear here.</p>
      )}
    </section>
  )
}

type SourcesProps = {
  ids: string[]
  notes: { id: string; title: string; open_url: string | null }[]
  byId: Map<string, GraphNode>
  colorOf: ColorOf
  onOpen(id: string): void
}

export function Sources({ ids, notes, byId, colorOf, onOpen }: SourcesProps) {
  const openOf = new Map(notes.map((note) => [note.id, note.open_url]))
  return (
    <section className="rail-section" aria-label="Sources of the answer">
      <h2>Sources</h2>
      {ids.length ? (
        <ol className="sources">
          {ids.map((id) => {
            const node = byId.get(id)
            const openUrl = openOf.get(id)
            return (
              <li key={id}>
                <button type="button" onClick={() => onOpen(id)}>
                  <span className="legend-dot" style={{ background: node ? colorOf(node) : undefined }} />
                  <span className="source-title">{node?.title ?? vaultTitle(id)}</span>
                  <span className="source-kind">{node ? KIND_WORDS[node.kind]?.[0] : id.startsWith('note:') ? 'vault note' : ''}</span>
                </button>
                {openUrl && (
                  <a className="source-open" href={openUrl}>
                    Open in Obsidian
                  </a>
                )}
              </li>
            )
          })}
        </ol>
      ) : (
        <p className="rail-empty">An answer taken from your notes lists them here.</p>
      )}
    </section>
  )
}

type RailProps = {
  children: ReactNode
  /** folded to a slim strip (wide windows only; the narrow-window drawer ignores it) */
  folded: boolean
  onFold(folded: boolean): void
  /** what the strip shows while folded: the reactor's state and its words */
  state: { state: string; word: string }
}

export function RightRail({ children, folded, onFold, state }: RailProps) {
  return (
    <aside className="rail" data-folded={folded || undefined} aria-label="Details">
      <button type="button" className="rail-fold" aria-expanded={!folded}
        aria-label={folded ? 'Show the details panel' : 'Hide the details panel'}
        title={folded ? 'Show the details panel' : 'Hide the details panel'} onClick={() => onFold(!folded)}>
        <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
          <path d={folded ? 'M15 5l-7 7 7 7' : 'M9 5l7 7-7 7'} fill="none" stroke="currentColor" strokeWidth="2"
            strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>
      {folded && <span className="rail-dot" data-state={state.state} role="img" aria-label={state.word} title={state.word} />}
      {children}
    </aside>
  )
}
