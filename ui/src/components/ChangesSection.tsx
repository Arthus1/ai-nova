import { useCallback, useEffect, useState } from 'react'
import { changeSummary, projectsApi, ProjectsError, type ChangeRepo, type ChangeStatus } from '../lib/projects'

function RepoRow({ changeId, repo }: { changeId: string; repo: ChangeRepo }) {
  const [open, setOpen] = useState(false)
  const [diff, setDiff] = useState<{ text: string; cut: boolean } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const added = repo.files.reduce((n, f) => n + f.added, 0)
  const removed = repo.files.reduce((n, f) => n + f.removed, 0)
  const test = repo.test ? (repo.test.code === 0 ? 'passed' : 'failed') : repo.has_test ? 'not run' : 'no tests'

  const toggle = () => {
    setOpen((o) => !o)
    if (!diff && repo.ahead > 0) projectsApi.diff(changeId, repo.name).then(setDiff, (e: Error) => setError(e.message))
  }

  return (
    <li className="changes-repo">
      <button type="button" className="changes-row" aria-expanded={open} onClick={toggle} disabled={repo.ahead === 0 && !repo.test}>
        <span className="changes-name"><b>{repo.name}</b>{repo.role && <span className="changes-role">{repo.role}</span>}</span>
        <span className="changes-stats">
          <span className="changes-count">
            {repo.ahead === 0 ? 'unchanged' : `${repo.ahead} ${repo.ahead === 1 ? 'commit' : 'commits'}, ${repo.files.length} ${repo.files.length === 1 ? 'file' : 'files'}`}
            {repo.ahead > 0 && <> <i className="changes-add">+{added}</i> <i className="changes-del">−{removed}</i></>}
          </span>
          <span className="changes-test" data-test={test}>{test === 'passed' ? 'tests passed' : test === 'failed' ? 'tests failed' : test}</span>
        </span>
      </button>
      {open && (
        <div className="changes-detail">
          {repo.test && repo.test.code !== 0 && <pre className="changes-diff">{repo.test.tail}</pre>}
          {error && <p className="answer-error">{error}</p>}
          {repo.ahead > 0 && (diff ? (
            <>
              <pre className="changes-diff">{diff.text}</pre>
              {diff.cut && <p className="run-note">The diff is longer than 400 KB; this is the start of it.</p>}
            </>
          ) : <p className="run-note">Loading the diff…</p>)}
        </div>
      )}
    </li>
  )
}

/** A project run's change: per repo what changed and whether its tests pass; Merge all or Discard. */
export function ChangesSection({ changeId, runActive }: { changeId: string; runActive: boolean }) {
  const [status, setStatus] = useState<ChangeStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    projectsApi.change(changeId).then(setStatus, (e: Error) => setError(e.message))
  }, [changeId])
  useEffect(load, [load, runActive]) // and again once the run ends: wrap-up commits and tests

  const act = async (work: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    try {
      await work()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
      load()
    }
  }
  const merge = () => act(async () => {
    try {
      await projectsApi.merge(changeId, false)
    } catch (e) {
      if (e instanceof ProjectsError && e.status === 412 && window.confirm(e.message)) await projectsApi.merge(changeId, true)
      else if (!(e instanceof ProjectsError && e.status === 412)) throw e
    }
  })
  const discard = () => {
    if (window.confirm('Throw away this change in every repo? The branches and their commits are deleted.')) void act(() => projectsApi.discard(changeId))
  }

  if (!status) return error ? <p className="answer-error">{error}</p> : null
  const open = status.state === 'open' && !status.in_place
  const anything = status.repos.some((r) => r.ahead > 0)
  return (
    <section className="changes" aria-label="Changes" data-state={status.state}>
      <header className="changes-head">
        <h3>Changes</h3>
        <span>{changeSummary(status)}</span>
      </header>
      {!status.in_place && (
        <ul className="changes-list">
          {status.repos.map((r) => <RepoRow key={r.name} changeId={changeId} repo={r} />)}
        </ul>
      )}
      {error && <p className="answer-error" role="alert">{error}</p>}
      {open && (
        <div className="run-actions">
          <button type="button" className="composer-send" disabled={busy || runActive || !anything} onClick={() => void merge()}
            title={runActive ? 'Wait for the run to finish' : anything ? 'Fast-forward every changed repo, or none of them' : 'Nothing to merge yet'}>
            Merge all
          </button>
          <button type="button" className="quiet" disabled={busy || runActive} onClick={discard}>Discard</button>
        </div>
      )}
    </section>
  )
}
