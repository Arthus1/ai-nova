import type { NodeDetail } from '../lib/api'
import { KIND_WORDS, type ColorOf } from '../lib/palette'

type Props = {
  node: NodeDetail
  colorOf: ColorOf
  onOpen(id: string): void
  onClose(): void
}

/** What one node is: its text, its kind, what it links to. All of it rendered as text. */
export function Inspector({ node, colorOf, onOpen, onClose }: Props) {
  const kind = KIND_WORDS[node.kind]?.[0] ?? node.kind
  return (
    <aside className="inspector" aria-label={`About ${node.title}`}>
      <header>
        <span className="legend-dot" style={{ background: colorOf(node) }} />
        <p className="inspector-kind">
          {kind}, {node.group}
        </p>
        <button type="button" className="quiet" onClick={onClose}>
          Close
        </button>
      </header>
      <h2>{node.title}</h2>
      <p className="inspector-text">{node.body || node.excerpt || 'This one has no text.'}</p>
      {node.open_url && (
        <a className="inspector-open" href={node.open_url}>
          Open in Obsidian
        </a>
      )}
      {node.neighbours.length > 0 && (
        <>
          <h3>Linked to</h3>
          <ul className="inspector-links">
            {node.neighbours.slice(0, 12).map((n) => (
              <li key={n.id}>
                <button type="button" onClick={() => onOpen(n.id)}>
                  {n.title}
                </button>
              </li>
            ))}
          </ul>
          {node.neighbours.length > 12 && (
            <p className="legend-more">and {node.neighbours.length - 12} more</p>
          )}
        </>
      )}
    </aside>
  )
}
