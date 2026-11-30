import { useCallback, useEffect, useReducer, useRef, useState } from 'react'
import {
  FAVORITES_START, favoritesReducer, kitchenApi, type Filter, type RecipeCard, type SearchPage, type SessionStatus,
} from '../lib/kitchen'
import { KitchenPlanner } from './KitchenPlanner'
import { KitchenShopping } from './KitchenShopping'
import { MyRecipes } from './MyRecipes'
import { RecipeEditor } from './RecipeEditor'
import { ErrorLine, Pic, RecipePanel } from './RecipePanel'

const NO_FAVORITES = new Set<number>()
const POLL_MS = 5000
const POLL_LIMIT_MS = 10 * 60 * 1000
const DURATIONS = [15, 30, 60]

type Tab = 'discover' | 'favorites' | 'mine' | 'planner' | 'shopping'
const TABS: [Tab, string][] = [
  ['discover', 'Discover'], ['favorites', 'Favorites'], ['mine', 'My recipes'], ['planner', 'Planner'], ['shopping', 'Shopping list'],
]
type Query = {
  q: string; category: string[]; ingredient_category: string[]; complexity?: string
  duration_max?: number; rating_min?: number
}

const SESSION_WORDS: Record<string, string> = {
  logged_in: 'Logged in', expired: 'Session expired', never: 'Not logged in', unknown: 'Not logged in',
}

function Card({ recipe, onOpen }: { recipe: RecipeCard; onOpen(): void }) {
  return (
    <li>
      <button type="button" className="kitchen-card" onClick={onOpen}>
        <Pic src={recipe.image} />
        <span className="kitchen-card-name">{recipe.name}</span>
        <span className="run-note">
          {[recipe.duration_min ? `${recipe.duration_min} min` : null, recipe.complexity,
            recipe.rating ? `${recipe.rating.toFixed(1)} ★` : null].filter(Boolean).join(' · ')}
        </span>
      </button>
    </li>
  )
}

function Grid({ page, loading, onOpen, onMore }: { page: SearchPage | null; loading: boolean; onOpen(id: number): void; onMore(): void }) {
  if (!page) return loading ? <p className="rail-empty" aria-busy="true">Looking…</p> : null
  return (
    <>
      <p className="run-note">{page.total} recipes</p>
      <ul className="kitchen-grid">
        {page.recipes.map((r) => <Card key={r.id} recipe={r} onOpen={() => onOpen(r.id)} />)}
      </ul>
      {page.page < page.total_pages && (
        <button type="button" className="quiet kitchen-more" disabled={loading} onClick={onMore}>Load more</button>
      )}
    </>
  )
}

type Props = { recipeId: number | null; onOpenRecipe(id: number | null): void }

/** Monsieur Cuisine recipes: Discover, Favorites and one recipe in a side panel. */
export function KitchenRoom({ recipeId, onOpenRecipe }: Props) {
  const [tab, setTab] = useState<Tab>('discover')
  const [session, setSession] = useState<SessionStatus | null>(null)
  const [waiting, setWaiting] = useState(false)
  const [error, setError] = useState<Error | null>(null)
  const [filters, setFilters] = useState<Filter[]>([])
  const [query, setQuery] = useState<Query>({ q: '', category: [], ingredient_category: [] })
  const [results, setResults] = useState<SearchPage | null>(null)
  const [searchLoading, setSearchLoading] = useState(false)
  const [favoritesLoading, setFavoritesLoading] = useState(false)
  const [sessionError, setSessionError] = useState<Error | null>(null)
  // the favorites' translation ids (see favoritesReducer); `partial` means ids not in the set may still be favorites
  const [fav, dispatchFav] = useReducer(favoritesReducer, FAVORITES_START)
  const [favorites, setFavorites] = useState<SearchPage | null>(null)
  const [favError, setFavError] = useState<Error | null>(null)
  // bumped when something changes that another tab shows, so that tab fetches again
  const [mineVersion, setMineVersion] = useState(0)
  const [planVersion, setPlanVersion] = useState(0)
  const [shoppingVersion, setShoppingVersion] = useState(0)
  // the recipe being edited: a recipe id, 'new', or null when the editor is closed
  const [editing, setEditing] = useState<number | 'new' | null>(null)
  const poll = useRef<number | null>(null)
  const mounted = useRef(true)
  const searchSeq = useRef(0)
  const favoritesSeq = useRef(0)
  const idsSeq = useRef(0)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])

  const loggedIn = session?.state === 'logged_in'

  const refreshSession = useCallback(
    () => kitchenApi.session().then((s) => { setSession(s); setSessionError(null); return s }, (e: Error) => { setSessionError(e); return null }),
    [],
  )
  const stopPolling = useCallback(() => {
    if (poll.current !== null) window.clearInterval(poll.current)
    poll.current = null
    setWaiting(false)
  }, [])
  useEffect(() => { void refreshSession(); return stopPolling }, [refreshSession, stopPolling])

  const login = useCallback(async () => {
    setSessionError(null)
    try {
      await kitchenApi.login()
    } catch (e) {
      if (mounted.current) setSessionError(e as Error)
      return
    }
    if (!mounted.current) return
    setWaiting(true)
    const started = Date.now()
    if (poll.current !== null) window.clearInterval(poll.current)
    poll.current = window.setInterval(async () => {
      const s = await refreshSession()
      if (s?.state === 'logged_in' || Date.now() - started > POLL_LIMIT_MS) stopPolling()
    }, POLL_MS)
  }, [refreshSession, stopPolling])

  useEffect(() => { kitchenApi.filters().then(setFilters, (e: Error) => setError(e)) }, [])

  const mergePages = (old: SearchPage | null, p: SearchPage, page: number): SearchPage => {
    if (page <= 1 || !old) return p
    const seen = new Set(old.recipes.map((r) => r.id))
    return { ...p, recipes: [...old.recipes, ...p.recipes.filter((r) => !seen.has(r.id))] }
  }

  const search = useCallback((q: Query, page: number) => {
    const seq = ++searchSeq.current
    setSearchLoading(true)
    setError(null)
    kitchenApi.search({ ...q, q: q.q.trim() || undefined, page }).then(
      (p) => seq === searchSeq.current && setResults((old) => mergePages(old, p, page)),
      (e: Error) => seq === searchSeq.current && setError(e),
    ).finally(() => seq === searchSeq.current && setSearchLoading(false))
  }, [])
  // a new query (chips or a submitted search box) starts again from page 1
  const [submitted, setSubmitted] = useState(query)
  useEffect(() => { search(submitted, 1) }, [submitted, search])

  const loadFavorites = useCallback((page: number) => {
    const seq = ++favoritesSeq.current
    setFavoritesLoading(true)
    setFavError(null)
    kitchenApi.favorites(page, 50).then(
      (p) => seq === favoritesSeq.current && setFavorites((old) => mergePages(old, p, page)),
      (e: Error) => seq === favoritesSeq.current && setFavError(e),
    ).finally(() => seq === favoritesSeq.current && setFavoritesLoading(false))
  }, [])

  // Every favorite's translation id (up to 10 pages), so the heart on a recipe is right whichever tab it was opened
  // from. The first page also fills the Favorites tab; only its failure shows on that tab (with Retry), a later
  // page's failure shows in the recipe panel.
  const loadFavoriteIds = useCallback(async () => {
    const seq = ++idsSeq.current
    dispatchFav({ type: 'loadStart', seq })
    for (let page = 1; page <= 10; page++) {
      let p: SearchPage
      try {
        p = await kitchenApi.favorites(page, 50)
      } catch (e) {
        if (seq !== idsSeq.current) return
        if (page === 1) setFavError(e as Error)
        dispatchFav({ type: 'loadFailed', seq, error: e as Error })
        return
      }
      if (seq !== idsSeq.current) return
      if (page === 1) { favoritesSeq.current++; setFavorites(p); setFavoritesLoading(false); setFavError(null) }
      dispatchFav({ type: 'pageLoaded', seq, ids: p.recipes.flatMap((r) => (r.translation_id === null ? [] : [r.translation_id])) })
      if (p.page >= p.total_pages) break
    }
    dispatchFav({ type: 'loadDone', seq })
  }, [])
  useEffect(() => {
    if (loggedIn) void loadFavoriteIds()
    else { idsSeq.current++; dispatchFav({ type: 'loggedOut' }); setFavorites(null); setFavError(null) }
  }, [loggedIn, loadFavoriteIds])

  // opening a recipe retries a set that is missing or partial, once per opening
  const favNow = useRef(fav)
  favNow.current = fav
  useEffect(() => {
    const f = favNow.current
    if (recipeId !== null && loggedIn && (f.ids === null || f.partial) && !f.loading) void loadFavoriteIds()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [recipeId])

  const toggleFavorite = async (translationId: number, make: boolean) => {
    if (make) await kitchenApi.addFavorite(translationId)
    else await kitchenApi.removeFavorite(translationId)
    dispatchFav({ type: 'toggled', id: translationId, on: make })
    loadFavorites(1)
  }

  const apply = (patch: Partial<Query>) => setSubmitted((q) => ({ ...q, ...patch }))
  const toggleIn = (key: 'category' | 'ingredient_category', id: string) =>
    apply({ [key]: submitted[key].includes(id) ? submitted[key].filter((x) => x !== id) : [...submitted[key], id] })
  const filter = (id: string) => filters.find((f) => f.identifier === id)
  const complexity = filter('complexity')

  const close = useCallback(() => onOpenRecipe(null), [onOpenRecipe])

  return (
    <div className="skills kitchen">
      <header className="skills-head">
        <div className="runs-tabs" role="tablist" aria-label="Kitchen">
          {TABS.map(([id, label]) => (
            <button key={id} type="button" role="tab" aria-selected={tab === id} onClick={() => setTab(id)}>{label}</button>
          ))}
        </div>
        <div className="kitchen-session">
          <span className="kitchen-badge" data-state={session?.state ?? 'unknown'}>
            {session ? SESSION_WORDS[session.state] : 'Checking…'}{loggedIn && session?.user ? ` · ${session.user.name}` : ''}
          </span>
          {session && !loggedIn && !waiting && <button type="button" className="quiet" onClick={() => void login()}>Log in</button>}
        </div>
        {waiting && <p className="run-note" role="status">A login window opened on the NOVA machine — sign in there.</p>}
      </header>
      <ErrorLine error={sessionError} onLogin={() => void login()} />
      {tab === 'discover' && <ErrorLine error={error} onLogin={() => void login()} />}

      <div className="kitchen-body">
        {tab === 'discover' && (
          <>
            <form className="kitchen-search" role="search" onSubmit={(e) => { e.preventDefault(); apply({ q: query.q }) }}>
              <label className="visually-hidden" htmlFor="kitchen-q">Search recipes</label>
              <input id="kitchen-q" value={query.q} placeholder="Search recipes" autoComplete="off"
                onChange={(e) => setQuery((q) => ({ ...q, q: e.target.value }))} />
              <button type="submit" className="composer-send">Search</button>
            </form>
            <div className="kitchen-chips" aria-label="Filters">
              {DURATIONS.map((m) => (
                <button key={m} type="button" className="kitchen-chip" aria-pressed={submitted.duration_max === m}
                  onClick={() => apply({ duration_max: submitted.duration_max === m ? undefined : m })}>≤ {m} min</button>
              ))}
              <button type="button" className="kitchen-chip" aria-pressed={submitted.rating_min === 4}
                onClick={() => apply({ rating_min: submitted.rating_min === 4 ? undefined : 4 })}>4+ ★</button>
              {complexity?.options.map((o) => (
                <button key={o.identifier} type="button" className="kitchen-chip" aria-pressed={submitted.complexity === o.identifier}
                  onClick={() => apply({ complexity: submitted.complexity === o.identifier ? undefined : o.identifier })}>{o.name}</button>
              ))}
            </div>
            {(['category', 'ingredientCategory'] as const).map((id) => {
              const key = id === 'category' ? 'category' : 'ingredient_category'
              const f = filter(id)
              return f && (
                <details key={id} className="kitchen-more-filters">
                  <summary>{id === 'category' ? 'Category' : 'Ingredient'}{submitted[key].length ? ` (${submitted[key].length})` : ''}</summary>
                  <div className="kitchen-chips">
                    {f.options.map((o) => (
                      <button key={o.identifier} type="button" className="kitchen-chip" aria-pressed={submitted[key].includes(o.identifier)}
                        onClick={() => toggleIn(key, o.identifier)}>{o.name}</button>
                    ))}
                  </div>
                </details>
              )
            })}
            <Grid page={results} loading={searchLoading} onOpen={onOpenRecipe} onMore={() => results && search(submitted, results.page + 1)} />
          </>
        )}
        {tab === 'favorites' && (
          <>
            {!loggedIn && <p className="run-note">Favorites live in your Monsieur Cuisine account. Log in to see them.</p>}
            <ErrorLine error={favError} onLogin={() => void login()} />
            {favError && !favorites && loggedIn && (
              <button type="button" className="quiet" disabled={fav.loading} aria-busy={fav.loading}
                onClick={() => void loadFavoriteIds()}>{fav.loading ? 'Retrying…' : 'Retry'}</button>
            )}
            {loggedIn && <Grid page={favorites} loading={favoritesLoading} onOpen={onOpenRecipe} onMore={() => favorites && loadFavorites(favorites.page + 1)} />}
          </>
        )}
        {tab === 'mine' && (
          <MyRecipes
            version={mineVersion}
            loggedIn={loggedIn}
            onLogin={() => void login()}
            onEdit={(id) => setEditing(id === null ? 'new' : id)}
            onChanged={() => setMineVersion((n) => n + 1)}
          />
        )}
        {tab === 'planner' && (
          <KitchenPlanner
            version={planVersion}
            onOpenRecipe={onOpenRecipe}
            onLogin={() => void login()}
            onShoppingChanged={() => setShoppingVersion((n) => n + 1)}
          />
        )}
        {tab === 'shopping' && <KitchenShopping version={shoppingVersion} onLogin={() => void login()} />}
      </div>

      {editing !== null && (
        <RecipeEditor
          key={editing}
          recipeId={editing === 'new' ? null : editing}
          onLogin={() => void login()}
          onClose={() => setEditing(null)}
          onChanged={() => setMineVersion((n) => n + 1)}
        />
      )}

      {recipeId !== null && (
        <RecipePanel
          recipeId={recipeId}
          favorites={loggedIn ? (fav.ids ?? NO_FAVORITES) : null}
          favoritesError={fav.error}
          onToggleFavorite={toggleFavorite}
          onLogin={() => void login()}
          onClose={close}
          onPlanChanged={() => setPlanVersion((n) => n + 1)}
          onShoppingChanged={() => setShoppingVersion((n) => n + 1)}
        />
      )}
    </div>
  )
}
