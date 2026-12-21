import { useCallback, useEffect, useRef, useState } from 'react'
import { changeSummary, projectsApi, ProjectsError, type ChangeRepo, type ChangeStatus } from '../lib/projects'
import { DiffView, type Review } from './DiffView'

type Diff = { text: string; cut: boolean }

function DiffText({ diff, repo, review, scope }: { diff: Diff; repo: string; review?: Review; scope?: string }) {
  return (
    <>
      {review ? <DiffView text={diff.text} repo={repo} review={review} scope={scope} /> : <pre className="changes-diff">{diff.text}</pre>}
      {diff.cut && <p className="run-note">The diff is longer than 400 KB; this is the start of it.</p>}
    </>
  )
}

/** Under one message of a project conversation: what that message alone changed, repo by repo. */
export function TurnChanges({ changeId, runId, repos, review }: { changeId: string; runId: string; repos: ChangeRepo[]; review: Review }) {
  const [open, setOpen] = useState(false)
  const [diffs, setDiffs] = useState<Record<string, Diff>>({})
  const [error, setError] = useState<string | null>(null)
  const touched = repos.filter((r) => r.turns?.[runId]?.length)
  if (!touched.length) return null
  const files = touched.flatMap((r) => r.turns![runId])
  const added = files.reduce((n, f) => n + f.added, 0)
  const removed = files.reduce((n, f) => n + f.removed, 0)
  const toggle = (now: boolean) => {
    setOpen(now)
    if (!now) return
    setError(null)
    for (const r of touched) {
      if (!diffs[r.name]) projectsApi.diff(changeId, r.name, runId).then((d) => setDiffs((all) => ({ ...all, [r.name]: d })), (e: Error) => setError(e.message))
    }
  }
  return (
    <details className="turn-changes" open={open} onToggle={(e) => toggle(e.currentTarget.open)}>
      <summary>
        Changed by this message: {files.length} {files.length === 1 ? 'file' : 'files'}
        {touched.length > 1 && ` in ${touched.length} repos`}
        <span className="changes-count"> <i className="changes-add">+{added}</i> <i className="changes-del">−{removed}</i></span>
      </summary>
      {open && (
        <div className="changes-detail">
          {error && <p className="answer-error">{error}</p>}
          {touched.map((r) => (
            <div key={r.name} className="changes-detail">
              {touched.length > 1 && <b>{r.name}</b>}
              {diffs[r.name] ? <DiffText diff={diffs[r.name]} repo={r.name} review={review} scope={runId} /> : !error && <p className="run-note">Loading the diff…</p>}
            </div>
          ))}
        </div>
      )}
    </details>
  )
}

function RepoRow({ changeId, repo, review }: { changeId: string; repo: ChangeRepo; review?: Review }) {
  const [open, setOpen] = useState(false)
  const [diff, setDiff] = useState<Diff | null>(null)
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
<DiffText diff={diff} repo={repo.name} review={review} />) : <p className="run-note">Loading the diff…</p>)}
        </div>
      )}
    </li>
  )
}

/** A project run's change: per repo what changed and whether its tests pass; Merge all or Discard. */
export function ChangesSection({ changeId, runActive, review, onStatus }: {
  changeId: string; runActive: boolean
  /** the diff review is on: diffs are shown file by file, and lines take comments */
  review?: Review
  onStatus?(status: ChangeStatus): void
}) {
  const [status, setStatus] = useState<ChangeStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const report = useRef(onStatus)
  report.current = onStatus

  const load = useCallback(() => {
    projectsApi.change(changeId).then((next) => {
      setStatus(next)
      report.current?.(next)
    }, (e: Error) => setError(e.message))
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
          {status.repos.map((r) => <RepoRow key={`${r.name}:${r.ahead}`} changeId={changeId} repo={r} review={review} />)}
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
