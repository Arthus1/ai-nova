import { RING_SEGMENTS, type RingState } from '../lib/ring'

type Props = { state: RingState; lit: number; word: string; size?: 'small' | 'large' }

const C = 130
const OUTER = 102
const INNER = 70

function point(r: number, degrees: number): [number, number] {
  const a = (degrees * Math.PI) / 180
  return [C + r * Math.sin(a), C - r * Math.cos(a)]
}

/** One segment of the ring, as an annular wedge between INNER and OUTER. */
function wedge(i: number): string {
  const step = 360 / RING_SEGMENTS
  const a0 = i * step + 3
  const a1 = (i + 1) * step - 3
  const [x1, y1] = point(OUTER, a0)
  const [x2, y2] = point(OUTER, a1)
  const [x3, y3] = point(INNER, a1)
  const [x4, y4] = point(INNER, a0)
  return `M${x1} ${y1} A${OUTER} ${OUTER} 0 0 1 ${x2} ${y2} L${x3} ${y3} A${INNER} ${INNER} 0 0 0 ${x4} ${y4}Z`
}

const SEGMENTS = Array.from({ length: RING_SEGMENTS }, (_, i) => wedge(i))

/** NOVA's state at a glance: a core that changes with the chat, segments that count running agents. */
export function ReactorRing({ state, lit, word, size = 'small' }: Props) {
  return (
    <figure className="reactor" data-state={state} data-size={size} role="img" aria-label={`NOVA: ${word}`}>
      <svg viewBox="0 0 260 260" aria-hidden="true">
        <defs>
          <radialGradient id={`core-${size}`}>
            <stop offset="0" className="reactor-core-stop" stopOpacity="0.85" />
            <stop offset="0.6" className="reactor-core-stop" stopOpacity="0.14" />
            <stop offset="1" className="reactor-core-stop" stopOpacity="0" />
          </radialGradient>
        </defs>
        <circle className="reactor-rim" cx={C} cy={C} r="120" />
        <circle className="reactor-rim reactor-rim-inner" cx={C} cy={C} r="112" />
        <g className="reactor-segments">
          {SEGMENTS.map((d, i) => (
            <path key={i} d={d} className="reactor-seg" data-lit={i < lit} style={{ animationDelay: `${i * 0.12}s` }} />
          ))}
        </g>
        <circle className="reactor-halo" cx={C} cy={C} r="54" />
        <circle cx={C} cy={C} r="48" fill={`url(#core-${size})`} className="reactor-glow" />
        <circle className="reactor-core" cx={C} cy={C} r="26" />
        <text className="reactor-mark" x={C} y={C + 4} textAnchor="middle">NOVA</text>
      </svg>
      <figcaption>{word}</figcaption>
    </figure>
  )
}
