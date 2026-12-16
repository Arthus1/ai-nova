import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { emptyRepo, projectsApi, type Project, type Repo } from '../lib/projects'

type Draft = { id?: string; name: string; notes: string; repos: Repo[] }
const blank = (): Draft => ({ name: '', notes: '', repos: [emptyRepo()] })

function ProjectForm({ draft, onSaved, onCancel }: { draft: Draft; onSaved(): void; onCancel(): void }) {
  const [form, setForm] = useState<Draft>(draft)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const setRepo = (i: number, patch: Partial<Repo>) =>
    setForm((f) => ({ ...f, repos: f.repos.map((r, j) => (j === i ? { ...r, ...patch } : r)) }))

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      await projectsApi.save({ name: form.name, notes: form.notes, repos: form.repos }, form.id)
      onSaved()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="new-run proj-form" onSubmit={(e) => { e.preventDefault(); void save() }}>
      <h2>{form.id ? `Edit ${draft.name}` : 'New project'}</h2>
      <label>
        <span>Name</span>
        <input value={form.name} placeholder="Telemetry" onChange={(e) => setForm({ ...form, name: e.target.value })} />
      </label>
      <label>
        <span>How the parts fit together (the agent reads this first)</span>
        <textarea rows={4} value={form.notes} placeholder="The CLI posts telemetry JSON to the API's /ingest; the web app reads it from the API."
          onChange={(e) => setForm({ ...form, notes: e.target.value })} />
      </label>
      {form.repos.map((r, i) => (
        <fieldset key={i} className="proj-repo">
          <legend>Repo {i + 1}</legend>
          <label className="proj-wide">
            <span>Folder (a git checkout; a folder that does not exist is created as an empty repo)</span>
            <input value={r.path} placeholder="~/projects/my-app" onChange={(e) => setRepo(i, { path: e.target.value })} />
          </label>
          <label>
            <span>Role</span>
            <input value={r.role} placeholder="CLI, Rust: runs commands and sends telemetry" onChange={(e) => setRepo(i, { role: e.target.value })} />
          </label>
          <label>
            <span>Short name (optional)</span>
            <input value={r.name} placeholder="the folder's name" onChange={(e) => setRepo(i, { name: e.target.value })} />
          </label>
          <label>
            <span>Base branch (optional)</span>
            <input value={r.base} placeholder="the current branch" onChange={(e) => setRepo(i, { base: e.target.value })} />
          </label>
          <label>
            <span>Test command (optional)</span>
            <input className="data" value={r.test} placeholder="cargo test" onChange={(e) => setRepo(i, { test: e.target.value })} />
          </label>
          <label>
            <span>Setup command (optional, runs in each fresh copy)</span>
            <input className="data" value={r.setup} placeholder="npm ci" onChange={(e) => setRepo(i, { setup: e.target.value })} />
          </label>
          {form.repos.length > 1 && (
            <button type="button" className="quiet proj-remove"
              onClick={() => setForm({ ...form, repos: form.repos.filter((_, j) => j !== i) })}>
              Remove this repo
            </button>
          )}
        </fieldset>
      ))}
      <button type="button" className="quiet proj-add" onClick={() => setForm({ ...form, repos: [...form.repos, emptyRepo()] })}>
        Add a repo
      </button>
      {error && <p className="answer-error">{error}</p>}
      <div className="run-actions">
        <button type="submit" className="composer-send" disabled={busy || !form.name.trim()}>Save project</button>
        <button type="button" className="quiet" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  )
}

/** The Projects tab: groups of repos an agent changes together. */
export function ProjectsPanel({ tabs }: { tabs: ReactNode }) {
  const [list, setList] = useState<Project[] | null>(null)
  const [editing, setEditing] = useState<Draft | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(() => {
    projectsApi.list().then(setList, (e: Error) => setError(e.message))
  }, [])
  useEffect(load, [load])

  const remove = async (p: Project) => {
    if (!window.confirm(`Delete the project "${p.name}"? Its repos are not touched.`)) return
    try {
      await projectsApi.remove(p.id)
      load()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <div className="sched">
      <div className="sched-head">
        {tabs}
        {!editing && <button type="button" className="composer-send" onClick={() => setEditing(blank())}>New project</button>}
      </div>
      <p className="sched-mode sched-mode-off proj-about">
        Repos that form one system. A run on a project sees and changes all of them, each on its own branch: you merge
        or discard the result (unless you tick Work in place, or only plan). Every project is also a workspace on the
        Runs tab. Work in one folder needs no project.
      </p>
      {error && <p className="answer-error">{error}</p>}
      {editing ? (
        <ProjectForm key={editing.id ?? 'new'} draft={editing} onCancel={() => setEditing(null)}
          onSaved={() => { setEditing(null); load() }} />
      ) : list && list.length === 0 ? (
        <p className="rail-empty">No projects yet. A project groups the repos of one system, so one run can change them together.</p>
      ) : (
        <ul className="sched-list proj-list">
          {(list ?? []).map((p) => (
            <li key={p.id}>
              <div className="sched-what">
                <b>{p.name}</b>
                <span>{p.repos.map((r) => r.name).join(', ')}</span>
                {p.notes && <span className="proj-notes">{p.notes}</span>}
              </div>
              <div className="sched-actions">
                <button type="button" className="quiet" onClick={() => setEditing({ ...p })}>Edit</button>
                <button type="button" className="quiet" onClick={() => void remove(p)}>Delete</button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
