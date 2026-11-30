import { useEffect, useState } from 'react'
import { bytes, untilText, uptime, verdictTitle, type ChoreItem, type SystemStatus } from '../lib/system'

const REFRESH_MS = 10_000

function Meter({ label, pct, detail }: { label: string; pct: number; detail: string }) {
  const level = pct >= 95 ? 'error' : pct >= 85 ? 'warn' : 'ok'
  return (
    <div className="sys-meter" data-level={level}>
      <div className="sys-meter-head"><span>{label}</span><span className="data">{pct.toFixed(0)} %</span></div>
      <div className="sys-meter-bar" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)}>
        <i style={{ width: `${Math.min(100, pct)}%` }} />
      </div>
      <span className="sys-meter-detail">{detail}</span>
    </div>
  )
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return <><dt>{label}</dt><dd>{children}</dd></>
}

function since(iso: string | null, now: Date): string {
  return iso ? `${uptime((now.getTime() - new Date(iso).getTime()) / 1000)}` : '—'
}

const LAST = { finished: ['✓', 'ok'], error: ['✗', 'error'], cancelled: ['–', 'warn'] } as Record<string, [string, string]>

function Chore({ item, now }: { item: ChoreItem; now: Date }) {
  const [mark, level] = item.last_status ? LAST[item.last_status] ?? ['…', 'warn'] : ['—', 'none']
  return (
    <li>
      <span className="sys-mark" data-level={level} aria-label={item.last_status ? `last run ${item.last_status}` : 'not run yet'}>{mark}</span>
      <span className="sys-chore">{item.label}</span>
      <span className="sys-when">{item.enabled ? untilText(item.next_run_at, now) : 'paused'}</span>
    </li>
  )
}

/** /api/system, refreshed every 10 s; the last good answer stays while a refresh fails. */
export function useSystem(): { data: SystemStatus | null; failed: boolean } {
  const [data, setData] = useState<SystemStatus | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    const load = () =>
      fetch('/api/system').then((r) => (r.ok ? r.json() : Promise.reject(r.status)))
        .then((d) => { setData(d); setFailed(false) }, () => setFailed(true))
    load()
    const timer = window.setInterval(load, REFRESH_MS)
    return () => window.clearInterval(timer)
  }, [])
  return { data, failed }
}

/** One line: all good, or what needs a look (fixed at the top of the Overview). */
export function SystemVerdict({ data, failed }: { data: SystemStatus | null; failed: boolean }) {
  if (!data) return failed ? <p className="answer-error">NOVA could not read the system status.</p> : null
  const { verdict } = data
  return (
    <div className="sys-verdict" data-status={verdict.status} role="status" aria-label="System">
      <b>{verdictTitle(verdict)}</b>
      {verdict.reasons.length > 0 && (
        <ul>{verdict.reasons.map((r) => <li key={r.text} data-level={r.level}>{r.text}</li>)}</ul>
      )}
      {failed && <span className="sys-stale">Showing the last status: NOVA did not answer the latest check.</span>}
    </div>
  )
}

export type Card = { id: string; title: string; wide?: boolean; full?: boolean; node: React.ReactNode }

/** The five System cards, each movable on the Overview. */
export function systemCards(data: SystemStatus | null): Card[] {
  if (!data) return []
  const now = new Date()
  const { host, services, schedules, skills, jev } = data
  const runner = services.runner
  const perCpu = host.load[0] / Math.max(host.cpus, 1)
  return [
    { id: 'host', title: host.hostname, node: (
      <section className="ov-card">
        <h2>{host.hostname}</h2>
        <dl className="sys-facts">
          <Fact label="Up">{uptime(host.uptime_s)}</Fact>
          <Fact label="Load"><span className="data">{host.load.map((l) => l.toFixed(2)).join(' · ')}</span> on {host.cpus} CPUs
            {perCpu >= 0.9 && <span className="sys-note"> ({perCpu.toFixed(1)} per CPU)</span>}</Fact>
        </dl>
        <Meter label="Memory" pct={host.mem.used_pct} detail={`${bytes(host.mem.used)} of ${bytes(host.mem.total)}`} />
        <Meter label={`Disk ${host.disk.mount}`} pct={host.disk.used_pct} detail={`${bytes(host.disk.free)} free of ${bytes(host.disk.total)}`} />
      </section>
    ) },
    { id: 'services', title: "NOVA's services", node: (
      <section className="ov-card">
        <h2>NOVA's services</h2>
        <dl className="sys-facts">
          <Fact label="Core">{services.core.state === 'active' ? `running for ${since(services.core.since, now)}` : services.core.state}
            {services.core.restarts ? `, restarted ${services.core.restarts}×` : ''}</Fact>
          <Fact label="Runner">{runner.state === 'active' ? `running for ${since(runner.since, now)}` : runner.state}
            {runner.restarts ? `, restarted ${runner.restarts}×` : ''}</Fact>
          <Fact label="Heartbeat">{runner.heartbeat_age_s == null ? 'none' : `${Math.round(runner.heartbeat_age_s)} s ago`}
            {runner.draining && <span className="sys-note"> · draining</span>}</Fact>
          <Fact label="Slots">{runner.slots_in_use} of {runner.max_parallel ?? '?'} in use</Fact>
          <Fact label="Backends">
            {Object.values(runner.backends).some(Boolean) ? (
              <span className="sys-chips">
                {Object.entries(runner.backends).filter(([, up]) => up).map(([name, up]) => (
                  <span key={name} className="sys-chip" data-up={up}>{name}</span>
                ))}
              </span>
            ) : '—'}
          </Fact>
        </dl>
      </section>
    ) },
    { id: 'chores', title: 'Scheduled chores', node: (
      <section className="ov-card">
        <h2>Scheduled chores</h2>
        <p className="sys-lead">
          {schedules.next ? <>Next: <b>{schedules.next.label}</b> {untilText(schedules.next.next_run_at, now)}</> : 'Nothing scheduled'}
          <span className="sys-note"> · {schedules.enabled} of {schedules.total} on</span>
        </p>
        <ul className="sys-chores">{schedules.items.map((item) => <Chore key={item.id} item={item} now={now} />)}</ul>
      </section>
    ) },
    { id: 'skills', title: 'Skills', node: (
      <section className="ov-card">
        <h2>Skills</h2>
        <dl className="sys-facts">
          <Fact label="Active">{skills.active}</Fact>
          <Fact label="Inactive">{skills.inactive}</Fact>
          <Fact label="Archived">{skills.archived}</Fact>
          <Fact label="Quarantined"><span className={skills.quarantined ? 'ov-bad' : undefined}>{skills.quarantined}</span></Fact>
          <Fact label="Security">{skills.findings} findings{skills.dangerous ? `, ${skills.dangerous} rated dangerous (trusted)` : ''}</Fact>
        </dl>
      </section>
    ) },
    { id: 'jev', title: 'Jev today', node: (
      <section className="ov-card">
        <h2>Jev today</h2>
        <dl className="sys-facts">
          <Fact label="Decisions"><span className="data">{jev.decisions}</span></Fact>
          <Fact label="Commands checked"><span className="data">{jev.gate_checks}</span></Fact>
          <Fact label="Blocked"><span className="data">{jev.blocks}</span></Fact>
          <Fact label="Asked you"><span className="data">{jev.asked}</span></Fact>
          <Fact label="Typical answer">{jev.median_ms == null ? '—' : `${jev.median_ms} ms`}</Fact>
        </dl>
      </section>
    ) },
  ]
}
