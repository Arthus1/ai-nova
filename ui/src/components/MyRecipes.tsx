import { useCallback, useEffect, useRef, useState } from 'react'
import { kitchenApi, type RecipeCard, type SearchPage } from '../lib/kitchen'
import { ErrorLine, Pic } from './RecipePanel'

const STATUSES: [string, string][] = [
  ['draft', 'Drafts'], ['pending', 'In review'], ['private-publish', 'Private'], ['publish', 'Public'],
  ['rejected', 'Rejected'], ['trash', 'Trash'],
]

type Action = 'private' | 'public' | 'delete' | 'restore'
const ACTION_LABEL: Record<Action, string> = {
  private: 'Publish privately', public: 'Submit for review', delete: 'Delete', restore: 'Restore',
}
const ACTION_WARNING: Record<Action, string> = {
  private: 'This publishes the recipe privately on your Lidl account.',
  public: 'This submits the recipe to Lidl for public review.',
  delete: 'This moves the recipe to the trash on your Lidl account.',
  restore: 'This moves the recipe back to your drafts.',
}
const actionsFor = (status: string): Action[] => {
  if (status === 'trash') return ['restore']
  if (status === 'draft' || status === 'rejected') return ['private', 'public', 'delete']
  if (status === 'private-publish') return ['public', 'delete']
  return ['delete']
}
const canEdit = (status: string) => ['draft', 'rejected', 'private-publish'].includes(status)

type Props = {
  /** changes when a recipe was saved or published, so the list is fetched again */
  version: number
  loggedIn: boolean
  onLogin(): void
  onEdit(id: number | null): void
  onChanged(): void
}

/** My recipes by status, with edit, publish, delete and restore (each write asks "Are you sure?" first). */
export function MyRecipes({ version, loggedIn, onLogin, onEdit, onChanged }: Props) {
  const [status, setStatus] = useState('draft')
  const [page, setPage] = useState<SearchPage | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<Error | null>(null)
  const [pending, setPending] = useState<{ id: number; action: Action } | null>(null)
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState<Error | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const seq = useRef(0)
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])

  const load = useCallback((which: string, pageNo: number) => {
    const mine = ++seq.current
    setLoading(true)
    setError(null)
    kitchenApi.myRecipes([which], pageNo).then(
      (p) => mine === seq.current && setPage((old) => {
        if (pageNo <= 1 || !old) return p
        const seen = new Set(old.recipes.map((r) => r.id))
        return { ...p, recipes: [...old.recipes, ...p.recipes.filter((r) => !seen.has(r.id))] }
      }),
      (e: Error) => mine === seq.current && setError(e),
    ).finally(() => mine === seq.current && setLoading(false))
  }, [])
  useEffect(() => {
    if (!loggedIn) { seq.current++; setPage(null); return }
    setPage(null)
    load(status, 1)
  }, [loggedIn, status, version, load])

  const chooseStatus = (id: string) => { setStatus(id); setPending(null); setNote(null); setActionError(null) }

  const confirm = async () => {
    if (!pending) return
    const { id, action } = pending
    setBusy(true)
    setActionError(null)
    setNote(null)
    try {
      if (action === 'private' || action === 'public') await kitchenApi.publish(id, action === 'public')
      else if (action === 'delete') await kitchenApi.deleteRecipe(id)
      else await kitchenApi.restoreRecipe(id)
      if (!mounted.current) return
      setPending(null)
      setNote(`${ACTION_LABEL[action]}: done.`)
      onChanged()
    } catch (e) {
      if (mounted.current) setActionError(e as Error)
    } finally {
      if (mounted.current) setBusy(false)
    }
  }

  const card = (r: RecipeCard) => {
    const st = r.status ?? status
    const asking = pending?.id === r.id ? pending.action : null
    return (
      <li key={r.id} className="my-recipe">
        <Pic src={r.image} />
        <div className="my-recipe-body">
          <span className="kitchen-card-name">{r.name}</span>
          <div className="kitchen-actions">
            {canEdit(st) && <button type="button" className="quiet" disabled={busy} onClick={() => onEdit(r.id)}>Edit</button>}
            {actionsFor(st).map((a) => (
              <button key={a} type="button" className="quiet" disabled={busy} onClick={() => { setPending({ id: r.id, action: a }); setActionError(null) }}>
                {ACTION_LABEL[a]}
              </button>
            ))}
          </div>
          {asking && (
            <div className="kitchen-confirm" role="alertdialog" aria-label={`Confirm ${ACTION_LABEL[asking]}`}>
              <p>{ACTION_WARNING[asking]} Are you sure?</p>
              <button type="button" className="composer-send" disabled={busy} onClick={() => void confirm()}>{busy ? 'Working…' : 'Confirm'}</button>
              <button type="button" className="quiet" disabled={busy} onClick={() => setPending(null)}>Cancel</button>
            </div>
          )}
        </div>
      </li>
    )
  }

  if (!loggedIn) return <p className="run-note">My recipes live in your Monsieur Cuisine account. Log in to see them.</p>
  return (
    <>
      <div className="my-recipes-bar">
        <div className="kitchen-chips" role="tablist" aria-label="Recipe status">
          {STATUSES.map(([id, label]) => (
            <button key={id} type="button" role="tab" className="kitchen-chip" aria-selected={status === id} aria-pressed={status === id}
              onClick={() => chooseStatus(id)}>{label}</button>
          ))}
        </div>
        <button type="button" className="composer-send" onClick={() => onEdit(null)}>New recipe</button>
      </div>
      {note && <p className="run-note" role="status">{note}</p>}
      <ErrorLine error={actionError} onLogin={onLogin} />
      <ErrorLine error={error} onLogin={onLogin} />
      {error && <button type="button" className="quiet" disabled={loading} onClick={() => load(status, page ? page.page + 1 : 1)}>Retry</button>}
      {!page && loading && <p className="rail-empty" aria-busy="true">Looking…</p>}
      {page && page.recipes.length === 0 && <p className="run-note">Nothing here.</p>}
      {page && (
        <ul className="my-recipes">{page.recipes.map(card)}</ul>
      )}
      {page && page.page < page.total_pages && (
        <button type="button" className="quiet kitchen-more" disabled={loading} onClick={() => load(status, page.page + 1)}>Load more</button>
      )}
    </>
  )
}
