import { Fragment, useEffect, useRef, useState } from 'react'
import type { BrainInfo } from '../lib/api'
import { ringState } from '../lib/ring'
import { cost, duration, STATUS_WORDS, type RunnerInfo } from '../lib/runs'
import type { Phase } from '../lib/state'
import type { Token } from '../lib/themes'
import { Systems } from './Systems'
import { systemCards, SystemVerdict, useSystem, type Card } from './SystemSection'
import { arrange, loadLayout, move, moveBefore, saveLayout } from '../lib/layout'
import { dayName, degrees, loadWeather, localDate, rain, type Weather } from '../lib/weather'

type Overview = {
  sources: { nova: boolean }
  tiles: { total_runs: number; active: number; finished: number; errors: number; avg_duration_s: number | null; compute_s: number; cost_usd: number }
  daily: { day: string; nova: number }[]
  recent: { id: string; where: string; title: string; status: string; backend: string | null; started: string | null; finished: string | null; cost: number | null }[]
  top_skills: { skill: string; runs: number; where: string[] }[]
  chat: { answers: number; median_first_word_ms: number | null; local: number; cloud: number }
  memory: { facts: number; budget_used: number; budget: number }
}
type Totals = { cost: number; input: number; output: number; cacheRead: number; cacheWrite: number; messages: number; unpriced: number }
type Usage = {
  daily: { day: string; cost: number; tokens: number }[]
  periods: Record<'today' | 'week' | 'month', { totals: Totals; by_source: Record<'nova' | 'interactive', Totals>; by_model: { model: string; cost: number; tokens: number }[] }>
}

type Props = {
  phase: Phase; activeRuns: number; brain: BrainInfo | null; runner: RunnerInfo | null; tokens: Record<Token, string>
  onOpenRun(id: string, where: string): void
}

// the cards in their default order; Arrange mode changes it per browser
const DEFAULT_ORDER = ['weather', 'tiles', 'host', 'services', 'chores', 'skills', 'jev', 'runs-chart', 'spend', 'recent', 'top-skills', 'chat']
const REFRESH_MS = 30_000
const WEATHER_MS = 10 * 60_000  // HA's forecast changes slowly
const EDGE_PX = 64  // a drag this near the top or bottom of the page scrolls it
const pct = (part: number, whole: number) => (whole ? `${Math.round((part / whole) * 100)} %` : '–')
const compact = (n: number) =>
  n >= 1e9 ? `${(n / 1e9).toFixed(1)} B` : n >= 1e6 ? `${(n / 1e6).toFixed(1)} M` : n >= 1e3 ? `${(n / 1e3).toFixed(1)} k` : String(Math.round(n))
const tokensOf = (t: Totals) => t.input + t.output + t.cacheRead + t.cacheWrite
const dollars = (n: number) => `$${n.toFixed(n < 10 ? 2 : 0)}`

function RunsChart({ daily }: { daily: Overview['daily'] }) {
  const max = Math.max(1, ...daily.map((d) => d.nova))
  const w = 28
  const h = 120
  return (
    <svg className="ov-chart" viewBox={`0 0 ${daily.length * w} ${h + 22}`} role="img"
      aria-label={`Runs per day for ${daily.length} days, at most ${max} in a day`}>
      {daily.map((d, i) => {
        const nova = (d.nova / max) * h
        return (
          <g key={d.day}>
            <title>{`${d.day}: ${d.nova} in NOVA`}</title>
            <rect x={i * w + 5} y={h - nova} width={w - 10} height={nova} className="ov-bar-nova" />
            {i % 2 === 1 && <text x={i * w + w / 2} y={h + 16} textAnchor="middle">{d.day.slice(8)}</text>}
          </g>
        )
      })}
    </svg>
  )
}

function SpendChart({ daily }: { daily: Usage['daily'] }) {
  const max = Math.max(0.01, ...daily.map((d) => d.cost))
  const w = 28
  const h = 70
  return (
    <svg className="ov-chart" viewBox={`0 0 ${daily.length * w} ${h}`} role="img" aria-label="Estimated cost per day">
      {daily.map((d, i) => (
        <rect key={d.day} x={i * w + 5} y={h - (d.cost / max) * h} width={w - 10} height={(d.cost / max) * h} className="ov-bar-spend">
          <title>{`${d.day}: ${dollars(d.cost)}, ${compact(d.tokens)} tokens`}</title>
        </rect>
      ))}
    </svg>
  )
}

export function OverviewRoom({ phase, activeRuns, brain, runner, tokens, onOpenRun }: Props) {
  const [data, setData] = useState<Overview | null>(null)
  const [spend, setSpend] = useState<Usage | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [period, setPeriod] = useState<'today' | 'week' | 'month'>('week')

  useEffect(() => {
    const load = () => {
      fetch('/api/overview').then((r) => r.json()).then(setData, (e) => setError(String(e)))
      fetch('/api/overview/usage').then((r) => r.json()).then(setSpend, () => setSpend(null))
    }
    load()
    const timer = window.setInterval(load, REFRESH_MS)
    return () => window.clearInterval(timer)
  }, [])

  const [weather, setWeather] = useState<Weather | null>(null)
  useEffect(() => {
    const load = () => { loadWeather().then(setWeather) }
    load()
    const timer = window.setInterval(load, WEATHER_MS)
    return () => window.clearInterval(timer)
  }, [])

  const system = useSystem()
  const [saved, setSaved] = useState<string[]>(loadLayout)
  const [arranging, setArranging] = useState(false)
  const [dragging, setDragging] = useState<string | null>(null)
  const [said, setSaid] = useState('')
  const page = useRef<HTMLDivElement>(null)

  const ring = ringState(phase, activeRuns)
  const t = data?.tiles
  const p = spend?.periods[period]

  const today = localDate()
  const cards: Card[] = [
    ...(weather ? [{ id: 'weather', title: 'Weather', full: true, node: (
      <section className="ov-card ov-weather" aria-label="Weather">
        <h2>Weather</h2>
        <div className="ov-weather-now">
          <b className="ov-big data">{degrees(weather.now.temperature, weather.units.temperature)}</b>
          <p>
            <span className="ov-weather-words">Now {weather.now.words}</span>
            {weather.now.wind !== null && <span className="ov-note">wind {Math.round(weather.now.wind)} {weather.units.wind}</span>}
            {weather.now.humidity !== null && <span className="ov-note">humidity {Math.round(weather.now.humidity)} %</span>}
          </p>
        </div>
        <ol className="ov-weather-days">
          {weather.days.map((d) => (
            <li key={d.date}>
              <span className="ov-weather-day">{dayName(d.date, today)}</span>
              <span className="ov-weather-words">{d.words}</span>
              <span className="data">
                {degrees(d.high, weather.units.temperature)}
                <span className="ov-weather-low"> / {degrees(d.low, weather.units.temperature)}</span>
              </span>
              <span className="ov-note">{rain(d, weather.units.precipitation)}</span>
            </li>
          ))}
        </ol>
        {weather.source && <p className="ov-note ov-weather-source">{weather.source}</p>}
      </section>
    ) }] : []),
    ...(t ? [{ id: 'tiles', title: 'Runs, 30 days', full: true, node: (
      <section className="ov-tiles" aria-label="Runs in the last 30 days">
        <div className="ov-tile"><span>Runs, 30 days</span><b className="data">{t.total_runs}</b></div>
        <div className="ov-tile"><span>Active now</span><b className="data">{t.active}</b></div>
        <div className="ov-tile"><span>Average run</span><b className="data">{t.avg_duration_s == null ? '–' : duration(t.avg_duration_s)}</b></div>
        <div className="ov-tile"><span>Compute time</span><b className="data">{duration(t.compute_s)}</b></div>
        <div className="ov-tile"><span>Finished</span><b className="data">{pct(t.finished, t.total_runs)}</b></div>
        <div className="ov-tile"><span>Failed</span><b className="data ov-bad">{pct(t.errors, t.total_runs)}</b></div>
      </section>
    ) }] : []),
    ...systemCards(system.data),
    ...(data ? [{ id: 'runs-chart', title: 'Agent runs, 14 days', wide: true, node: (
      <section className="ov-card">
        <h2>Agent runs, last 14 days</h2>
        <p className="ov-legend"><i className="ov-key-nova" /> NOVA</p>
        <RunsChart daily={data.daily} />
      </section>
    ) }] : []),
    { id: 'spend', title: 'Spend and tokens', node: (
      <section className="ov-card">
        <h2>Spend and tokens</h2>
        <div className="ov-periods" role="tablist">
          {(['today', 'week', 'month'] as const).map((key) => (
            <button key={key} type="button" role="tab" aria-selected={period === key} onClick={() => setPeriod(key)}>
              {key === 'today' ? 'Today' : key === 'week' ? '7 days' : '30 days'}
            </button>
          ))}
        </div>
        {p ? (
          <>
            <p className="ov-big data">{dollars(p.totals.cost)}</p>
            <p className="ov-note">
              {compact(tokensOf(p.totals))} tokens in {p.totals.messages} messages, at API list prices
            </p>
            <dl className="timings">
              <dt>You, in Claude Code</dt><dd className="data">{dollars(p.by_source.interactive.cost)}</dd>
              <dt>NOVA runs</dt><dd className="data">{dollars(p.by_source.nova.cost)}</dd>
              {p.by_model.slice(0, 3).map((m) => (
                <Fragment key={m.model}><dt>{m.model}</dt><dd className="data">{dollars(m.cost)}</dd></Fragment>
              ))}
            </dl>
            {spend && <SpendChart daily={spend.daily} />}
          </>
        ) : (
          <p className="rail-empty">Reading Claude Code transcripts…</p>
        )}
      </section>
    ) },
    ...(data ? [
      { id: 'recent', title: 'Recent runs', node: (
        <section className="ov-card">
          <h2>Recent runs</h2>
          <ul className="ov-list">
            {data.recent.map((r) => (
              <li key={`${r.where}-${r.id}`}>
                <button type="button" onClick={() => onOpenRun(r.id, r.where)}>
                  <span className="run-status" data-status={r.status}>{STATUS_WORDS[r.status as 'finished'] ?? r.status}</span>
                  <span className="ov-list-title">{r.title}</span>
                  <span className="ov-where">nova</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      ) },
      { id: 'top-skills', title: 'Top skills', node: (
        <section className="ov-card">
          <h2>Top skills, 30 days</h2>
          <ul className="ov-list">
            {data.top_skills.map((s) => (
              <li key={s.skill}>
                <span className="ov-list-title">{s.skill}</span>
                <span className="ov-where">{s.where.join(', ')}</span>
                <b className="data">{s.runs}</b>
              </li>
            ))}
          </ul>
        </section>
      ) },
      { id: 'chat', title: 'Chat and memory', node: (
        <section className="ov-card">
          <h2>Chat, 30 days</h2>
          <dl className="timings">
            <dt>Answers</dt><dd className="data">{data.chat.answers}</dd>
            <dt>Median first word</dt>
            <dd className="data">{data.chat.median_first_word_ms == null ? '–' : `${(data.chat.median_first_word_ms / 1000).toFixed(1)} s`}</dd>
            <dt>On this machine</dt><dd className="data">{data.chat.local}</dd>
            <dt>In the cloud</dt><dd className="data">{data.chat.cloud}</dd>
          </dl>
          <h2 className="ov-sub">Memory</h2>
          <dl className="timings">
            <dt>Facts</dt><dd className="data">{data.memory.facts}</dd>
            <dt>Budget used</dt><dd className="data">{pct(data.memory.budget_used, data.memory.budget)}</dd>
          </dl>
          {t && <p className="ov-note">Run cost, 30 days: {cost(t.cost_usd) || '$0'}</p>}
        </section>
      ) },
    ] : []),
  ]
  const byId = new Map(cards.map((c) => [c.id, c]))
  const order = arrange(DEFAULT_ORDER, saved)
  const shown = order.flatMap((id) => byId.get(id) ?? [])
  const titleOf = (id: string) => byId.get(id)?.title ?? id
  const commit = (next: string[], message: string) => {
    setSaved(next)
    saveLayout(next)
    setSaid(message)
  }

  return (
    <div className="overview" ref={page} onDragOver={(e) => {
      // a card dragged to the page's top or bottom edge scrolls it, so it can reach any place
      const el = page.current
      if (!dragging || !el) return
      const box = el.getBoundingClientRect()
      if (e.clientY < box.top + EDGE_PX) el.scrollBy(0, -24)
      else if (e.clientY > box.bottom - EDGE_PX) el.scrollBy(0, 24)
    }}>
      <Systems ring={ring} tokens={tokens} status={(
          <dl className="ov-status">
            <dt>Brain</dt>
            <dd>{brain ? `${brain.model}, ${brain.where === 'cloud' ? 'in the cloud' : 'on this machine'}` : 'not answering'}</dd>
            <dt>Runner</dt>
            <dd>{runner?.alive ? `running, ${runner.slots_in_use} of ${runner.max_parallel} slots in use` : 'not running (uv run nova runner)'}</dd>
            <dt>Memory</dt>
            <dd>{data ? `${data.memory.facts} facts` : '…'}</dd>
            <dt>Counting</dt>
            <dd>{data ? 'runs from NOVA' : '…'}</dd>
          </dl>
      )} />

      {error && <p className="answer-error">{error}</p>}

      <SystemVerdict data={system.data} failed={system.failed} />

      <div className="ov-arrange-bar">
        {arranging ? (
          <>
            <p>Drag a card by its bar, or use its arrows. The order is kept in this browser.</p>
            <button type="button" className="quiet" onClick={() => { setSaved([]); saveLayout(null); setSaid('Cards back in their default order.') }}>
              Reset to default
            </button>
            <button type="button" className="composer-send" onClick={() => setArranging(false)}>Done</button>
          </>
        ) : (
          <button type="button" className="quiet" onClick={() => setArranging(true)}>Arrange cards</button>
        )}
        <span className="visually-hidden" aria-live="polite">{said}</span>
      </div>

      <div className="ov-grid" data-arranging={arranging || undefined}>
        {shown.map((c, i) => (
          <div key={c.id} className={`ov-widget${c.wide ? ' ov-wide' : ''}${c.full ? ' ov-full' : ''}`}
            data-dragging={dragging === c.id || undefined} draggable={arranging}
            onDragStart={(e) => { if (!arranging) return; setDragging(c.id); e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', c.id) }}
            onDragEnd={() => setDragging(null)}
            onDragOver={(e) => { if (dragging) e.preventDefault() }}
            onDrop={(e) => {
              e.preventDefault()
              if (dragging && dragging !== c.id) commit(moveBefore(order, dragging, c.id), `${titleOf(dragging)} moved before ${c.title}.`)
              setDragging(null)
            }}>
            {!arranging && (
              // drag a card by its grip at any time; Arrange mode adds the arrows (and the keyboard)
              <span className="ov-grip" draggable aria-hidden="true" title={`Drag to move ${c.title}`}
                onDragStart={(e) => {
                  setDragging(c.id)
                  e.dataTransfer.effectAllowed = 'move'
                  e.dataTransfer.setData('text/plain', c.id)
                  const card = e.currentTarget.parentElement
                  if (card) e.dataTransfer.setDragImage(card, card.offsetWidth - 16, 16)
                }}
                onDragEnd={() => setDragging(null)}>⠿</span>
            )}
            {arranging && (
              <div className="ov-widget-bar">
                <span className="ov-handle" aria-hidden="true">⠿</span>
                <span className="ov-widget-title">{c.title}</span>
                <button type="button" className="quiet" aria-label={`Move ${c.title} earlier`} disabled={i === 0}
                  onClick={() => commit(move(order, c.id, -1), `${c.title} moved earlier.`)}>←</button>
                <button type="button" className="quiet" aria-label={`Move ${c.title} later`} disabled={i === shown.length - 1}
                  onClick={() => commit(move(order, c.id, 1), `${c.title} moved later.`)}>→</button>
              </div>
            )}
            {c.node}
          </div>
        ))}
      </div>
    </div>
  )
}
