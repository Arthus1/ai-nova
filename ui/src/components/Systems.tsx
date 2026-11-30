import { Component, Suspense, lazy, useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import {
  STATE_WORD, ago, fetchConnections, firstProblem, grouped, headline, summary, type Checked, type Connection,
} from '../lib/connections'
import type { RingState } from '../lib/ring'
import type { Token } from '../lib/themes'
import { ReactorRing } from './ReactorRing'

const OrbitScene = lazy(() => import('./OrbitScene'))
const POLL_MS = 30_000

/** No WebGL (or it broke): the names below the scene still tell the whole story. */
class SceneGuard extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  render() {
    return this.state.failed ? <p className="systems-noscene">The 3D view needs WebGL; the list below has everything.</p> : this.props.children
  }
}

function useStill(): boolean {
  const query = typeof window !== 'undefined' ? window.matchMedia('(prefers-reduced-motion: reduce)') : null
  const [still, setStill] = useState(() => !!query?.matches)
  useEffect(() => {
    if (!query) return
    const change = () => setStill(query.matches)
    query.addEventListener('change', change)
    return () => query.removeEventListener('change', change)
  }, [query])
  return still
}

type Props = { ring: { state: RingState; lit: number; word: string }; tokens: Record<Token, string>; status: ReactNode }

/** The top of the Overview: NOVA's reactor with every connection orbiting it, and what that means. */
export function Systems({ ring, tokens, status }: Props) {
  const [checked, setChecked] = useState<Checked | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [picked, setPicked] = useState<string | null>(null)
  const [hovered, setHovered] = useState<string | null>(null)
  const [now, setNow] = useState(() => Date.now() / 1000)
  const still = useStill()

  const load = useCallback(async (fresh: boolean) => {
    setBusy(true)
    try {
      setChecked(await fetchConnections(fresh))
      setError(null)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
      setNow(Date.now() / 1000)
    }
  }, [])

  useEffect(() => {
    void load(false)
    const poll = window.setInterval(() => void load(false), POLL_MS)
    const clock = window.setInterval(() => setNow(Date.now() / 1000), 5000)
    return () => {
      window.clearInterval(poll)
      window.clearInterval(clock)
    }
  }, [load])

  const list = useMemo(() => checked?.connections ?? [], [checked])
  const shown: Connection | null = list.find((c) => c.id === (hovered ?? picked)) ?? (picked ? null : firstProblem(list))
  const tone = list.some((c) => c.state === 'down') ? 'down' : list.some((c) => c.state === 'warn') ? 'warn' : 'ok'
  const colors = useMemo(() => ({
    ok: tokens.ok, warn: tokens.gold, down: tokens.alarm, off: tokens.haze,
    orbit: tokens['rim-strong'], label: tokens.starlight, accent: tokens.gold,
  }), [tokens])
  const pick = (id: string) => setPicked((p) => (p === id ? null : id))

  return (
    <section className="systems" aria-labelledby="systems-verdict">
      <div className="systems-stage">
        <SceneGuard>
          <Suspense fallback={null}>
            <OrbitScene connections={list} selected={shown?.id ?? null} hovered={hovered} colors={colors} still={still}
              onSelect={pick} onHover={setHovered} />
          </Suspense>
        </SceneGuard>
        <div className="systems-core"><ReactorRing {...ring} size="large" /></div>
      </div>

      <div className="systems-read">
        <h2 id="systems-verdict" className="systems-verdict" data-tone={tone}>{headline(list)}</h2>
        {checked && (
          <p className="systems-count">
            {summary(list)}
            <button type="button" className="link-button" disabled={busy} onClick={() => void load(true)}>
              {busy ? 'checking…' : 'check again'}
            </button>
          </p>
        )}
        {error && <p className="answer-error" role="alert">{error}</p>}
        {status}
        <div className="systems-focus" aria-live="polite">
          {shown ? (
            <>
              <p className="systems-focus-head">
                <span className="systems-dot" data-state={shown.state} aria-hidden="true" />
                <b>{shown.name}</b>
                <span>{STATE_WORD[shown.state]}</span>
              </p>
              <p>{shown.detail}</p>
              <p className="systems-when">{shown.group}, checked {ago(shown.checked_at, now)} in {shown.ms} ms</p>
            </>
          ) : (
            <p className="systems-hint">Point at a light, or a name below, to see how it answers.</p>
          )}
        </div>
      </div>

      <div className="systems-names">
        {grouped(list).map(([group, items]) => (
          <div key={group} className="systems-group" role="group" aria-label={group}>
            <span className="systems-group-name">{group}</span>
            {items.map((c) => (
              <button key={c.id} type="button" data-state={c.state} aria-pressed={picked === c.id}
                onMouseEnter={() => setHovered(c.id)} onMouseLeave={() => setHovered(null)}
                onFocus={() => setHovered(c.id)} onBlur={() => setHovered(null)} onClick={() => pick(c.id)}
                title={`${c.name}: ${STATE_WORD[c.state]}`}>
                <span className="systems-dot" data-state={c.state} aria-hidden="true" />
                {c.name}
                <span className="visually-hidden">, {STATE_WORD[c.state]}</span>
              </button>
            ))}
          </div>
        ))}
      </div>
    </section>
  )
}
