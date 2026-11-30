import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  actionsFor, filterSkills, skillsApi, type Action, type Draft, type Filter, type Plugin, type ScanAll, type Skill,
  type SkillDetail,
} from '../lib/skills'

type Tab = 'skills' | 'drafts' | 'plugins' | 'scan'
type Props = { onDraftsChanged(count: number): void }

const ACTION_LABEL: Record<Action, string> = {
  active: 'Activate', inactive: 'Make inactive', archived: 'Archive', approve: 'Approve', delete: 'Delete for good', trust: 'Trust it',
}
const VERDICT_WORD: Record<string, string> = { safe: 'safe', caution: 'caution', dangerous: 'dangerous' }

function stateWord(s: Skill): string {
  if (s.quarantined) return 'quarantined'
  if (s.source === 'plugin') return s.status === 'archived' ? 'plugin off' : 'plugin'
  return s.status
}

function SkillPage({ id, onChanged }: { id: string; onChanged(): void }) {
  const [detail, setDetail] = useState<SkillDetail | null>(null)
  const [error, setError] = useState<string | null>(null) // an action that failed: shown above the buttons
  const [loadError, setLoadError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    setDetail(null)
    setError(null)
    setLoadError(null)
    skillsApi.detail(id).then(setDetail, (e: Error) => setLoadError(e.message))
  }, [id])

  if (loadError) return <div className="skill-page"><p className="answer-error">{loadError}</p></div>
  if (!detail) return <div className="skill-page" aria-busy="true" />
  const { skill, findings, usage } = detail

  const act = async (action: Action) => {
    if (action === 'delete' && !window.confirm(`Delete ${skill.name} for good? This cannot be undone.`)) return
    setBusy(true)
    setError(null)
    try {
      if (action === 'delete') await skillsApi.remove(skill.path)
      else if (action === 'approve') await skillsApi.approve(skill.name, skill.path)
      else if (action === 'trust') await skillsApi.trust(detail.trustKey)
      else await skillsApi.transition(skill.path, action)
      onChanged()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const actions = actionsFor(skill, { trusted: detail.trusted, linked: !!detail.linkedTo })
  return (
    <article className="skill-page">
      <header>
        <h2>{skill.name}</h2>
        <p className="run-meta">
          <span className="skill-state" data-state={stateWord(skill)}>{stateWord(skill)}</span>
          <span>{skill.domain}</span>
          <span>{skill.source === 'plugin' ? skill.plugin : 'your skill'}</span>
          <span className="skill-verdict" data-verdict={skill.securityVerdict}>{VERDICT_WORD[skill.securityVerdict ?? ''] ?? 'not scanned'}</span>
          {skill.securityVerdict === 'dangerous' && detail.trusted && <span className="skill-trusted">trusted by you</span>}
          <span className="data">{usage.use_count} uses{usage.last_used_at ? `, last ${usage.last_used_at.slice(0, 10)}` : ''}</span>
        </p>
        <p>{skill.description}</p>
      </header>
      {detail.linkedTo && (
        <p className="skill-link">
          A link to <span className="data">{detail.linkedTo}</span>. Its text and its active/inactive state are changed
          where it lives.{' '}
          {'NOVA only moves the link (archive, restore, quarantine).'}
        </p>
      )}
      {error && <p className="answer-error" role="alert">{error}</p>}
      <div className="run-actions">
        {actions.map((action) => (
          <button key={action} type="button" disabled={busy}
            className={action === 'delete' ? 'composer-stop' : action === actions[0] ? 'composer-send' : 'quiet'}
            onClick={() => act(action)}>
            {action === 'trust' ? (skill.quarantined ? 'Trust and restore' : 'Trust it')
              : skill.source === 'plugin' ? (action === 'active' ? 'Turn the plugin on' : 'Turn the plugin off') : ACTION_LABEL[action]}
          </button>
        ))}
        {skill.pluginSynced && <p className="run-note">Synced from your claude.ai account: change it there.</p>}
        {actions.includes('trust') && !skill.quarantined && (
          <p className="run-note">The scan calls it dangerous and it is not trusted, so the owner of skills quarantines it. Trust it if you want to keep it.</p>
        )}
      </div>
      {findings.length > 0 && (
        <section>
          <h3>Security scan: {detail.summary}</h3>
          <ul className="skill-findings">
            {findings.map((f) => (
              <li key={`${f.patternId}-${f.line}`} data-severity={f.severity}>
                <b>{f.severity}</b> {f.description} <span className="data">line {f.line}: {f.match}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
      <section>
        <h3>SKILL.md</h3>
        <pre className="skill-text">{detail.text}</pre>
        <p className="run-note data">{skill.path}</p>
      </section>
    </article>
  )
}

/** Every skill: find one, see what the scan says, move it through its life; drafts, plugins, scan all. */
export function SkillsRoom({ onDraftsChanged }: Props) {
  const [tab, setTab] = useState<Tab>('skills')
  const [all, setAll] = useState<Skill[]>([])
  const [drafts, setDrafts] = useState<Draft[]>([])
  const [plugins, setPlugins] = useState<Plugin[]>([])
  const [scanned, setScanned] = useState<ScanAll | null>(null)
  const [filter, setFilter] = useState<Filter>({})
  const [open, setOpen] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [version, setVersion] = useState(0)

  const load = useCallback(() => {
    skillsApi.list().then(setAll, (e: Error) => setError(e.message))
    skillsApi.drafts().then((d) => {
      setDrafts(d.candidates)
      onDraftsChanged(d.candidates.length)
    }, () => {})
    skillsApi.plugins().then((p) => setPlugins(p.plugins), () => {})
  }, [onDraftsChanged])

  useEffect(load, [load])
  const changed = () => {
    load()
    setVersion((v) => v + 1)
  }

  const shown = useMemo(() => filterSkills(all, filter), [all, filter])
  const set = (key: keyof Filter) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setFilter((f) => ({ ...f, [key]: e.target.value || undefined }))

  const tabs: [Tab, string][] = [
    ['skills', `Skills ${all.length}`], ['drafts', `Drafts ${drafts.length}`], ['plugins', `Plugins ${plugins.length}`], ['scan', 'Scan all'],
  ]

  return (
    <div className="skills">
      <header className="skills-head">
        <div className="runs-tabs" role="tablist" aria-label="Skills">
          {tabs.map(([id, label]) => (
            <button key={id} type="button" role="tab" aria-selected={tab === id} onClick={() => setTab(id)}>{label}</button>
          ))}
        </div>
      </header>
      {error && <p className="answer-error">{error}</p>}

      {tab === 'skills' && (
        <div className="skills-split">
          <div className="skills-list">
            <div className="skills-filters">
              <label className="visually-hidden" htmlFor="skill-find">Find a skill</label>
              <input id="skill-find" placeholder="Find a skill" value={filter.text ?? ''} onChange={set('text')} />
              <select aria-label="Status" value={filter.status ?? ''} onChange={set('status')}>
                <option value="">any status</option>
                {['active', 'inactive', 'draft', 'archived', 'quarantined'].map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
              <select aria-label="Source" value={filter.source ?? ''} onChange={set('source')}>
                <option value="">any source</option>
                <option value="user">yours</option>
                <option value="plugin">plugins</option>
              </select>
              <select aria-label="Scan verdict" value={filter.verdict ?? ''} onChange={set('verdict')}>
                <option value="">any verdict</option>
                {['dangerous', 'caution', 'safe'].map((v) => <option key={v} value={v}>{v}</option>)}
              </select>
            </div>
            <ul>
              {shown.map((s) => (
                <li key={s.id}>
                  <button type="button" aria-current={open === s.id ? 'true' : undefined} onClick={() => setOpen(s.id)}>
                    <i className="skill-dot" data-verdict={s.securityVerdict} aria-label={s.securityVerdict} />
                    <span className="runs-title">{s.id}</span>
                    <span className="runs-meta">{stateWord(s)} · {s.domain}</span>
                  </button>
                </li>
              ))}
              {shown.length === 0 && <li className="rail-empty">No skill matches.</li>}
            </ul>
          </div>
          {open ? <SkillPage key={`${open}-${version}`} id={open} onChanged={changed} /> : <div className="skill-page"><p className="rail-empty">Pick a skill.</p></div>}
        </div>
      )}

      {tab === 'drafts' && (
        <div className="skills-cards">
          {drafts.length === 0 && <p className="rail-empty">No drafts waiting. New skills made by agents land here first.</p>}
          {drafts.map((d) => (
            <article key={d.path} className="ov-card">
              <h2>{d.name} <span className="ov-where">{d.domain}</span></h2>
              <p>{d.description}</p>
              <pre className="skill-text">{d.body}{d.truncated ? '\n…' : ''}</pre>
              <div className="run-actions">
                <button type="button" className="composer-send"
                  onClick={() => skillsApi.approve(d.name, d.path).then(changed, (e: Error) => setError(e.message))}>Approve</button>
                <button type="button" className="quiet" onClick={() => {
                  const reason = window.prompt(`Why reject ${d.name}? (it is deleted)`)
                  if (reason !== null) skillsApi.reject(d.path, reason).then(changed, (e: Error) => setError(e.message))
                }}>Reject</button>
              </div>
            </article>
          ))}
        </div>
      )}

      {tab === 'plugins' && (
        <ul className="sched-list">
          {plugins.map((p) => (
            <li key={p.key} data-enabled={p.enabled}>
              <div className="sched-what">
                <b>{p.key}</b>
                <span>{p.description || 'no description'}{p.version ? ` · ${p.version}` : ''}</span>
              </div>
              <div className="sched-next">
                <span>Ships</span>
                <b>{[p.skills.length && `${p.skills.length} skills`, p.commands.length && `${p.commands.length} commands`,
                  p.agents.length && `${p.agents.length} agents`, p.hasHooks && 'hooks', p.hasMcp && 'MCP'].filter(Boolean).join(', ') || 'nothing'}</b>
              </div>
              <div className="sched-last"><span>State</span><b>{p.enabled ? 'on' : 'off'}{p.origin === 'synced' ? ' · claude.ai' : ''}</b></div>
              <div className="sched-actions">
                {p.origin === 'synced' ? <span className="run-note">change on claude.ai</span> : p.skills.length > 0 && (
                  <button type="button" className="quiet" onClick={() =>
                    skillsApi.transition(`${p.dir}/skills/${p.skills[0]}/SKILL.md`, p.enabled ? 'archived' : 'active').then(changed, (e: Error) => setError(e.message))}>
                    {p.enabled ? 'Turn off' : 'Turn on'}
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}

      {tab === 'scan' && (
        <div className="skills-cards">
          <div className="run-actions">
            <button type="button" className="composer-send" onClick={() => skillsApi.scanAll().then(setScanned, (e: Error) => setError(e.message))}>
              Scan every skill
            </button>
            <span className="run-note">Reads every SKILL.md with the security scan; moves nothing.</span>
          </div>
          {scanned && (
            <>
              <p className="data">{scanned.counts.total} skills: {scanned.counts.dangerous} dangerous, {scanned.counts.caution} caution, {scanned.counts.safe} safe</p>
              <ul className="ov-list">
                {scanned.results.filter((r) => r.verdict !== 'safe').map((r) => (
                  <li key={r.skillId}>
                    <button type="button" onClick={() => { setOpen(r.skillId); setTab('skills') }}>
                      <span className="skill-verdict" data-verdict={r.verdict}>{r.verdict}</span>
                      <span className="ov-list-title">{r.skillId}</span>
                      <span className="ov-where">{r.summary}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}
    </div>
  )
}
