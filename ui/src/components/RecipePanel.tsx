import { useEffect, useMemo, useRef, useState } from 'react'
import {
  formatStep, kitchenApi, KitchenError, scaleAmount,
  type PlanSlot, type RecipeDetail, type Review,
} from '../lib/kitchen'

const SLOTS: [PlanSlot, string][] = [['breakfast', 'Breakfast'], ['lunch', 'Lunch'], ['dinner', 'Dinner'], ['snack', 'Snack']]

const today = () => {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

/** A recipe photo; a failed load shows a neutral block and is not retried (uncached images are paced by the core). */
export function Pic({ src, alt = '' }: { src: string | null; alt?: string }) {
  const [failed, setFailed] = useState(false)
  if (!src || failed) return <span className="kitchen-pic kitchen-pic-empty" aria-hidden="true" />
  return <img className="kitchen-pic" src={src} alt={alt} loading="lazy" onError={() => setFailed(true)} />
}

export function ErrorLine({ error, onLogin }: { error: Error | null; onLogin?: () => void }) {
  if (!error) return null
  const needsLogin = error instanceof KitchenError && error.loginNeeded
  return (
    <p className="answer-error kitchen-error" role="alert">
      {error.message}
      {needsLogin && onLogin && <button type="button" className="quiet" onClick={onLogin}>Log in</button>}
    </p>
  )
}

const stars = (rating: number | null) => (rating === null ? '' : `${rating.toFixed(1)} ★`)

type Props = {
  recipeId: number
  /** translation ids of the favorites; null while they are unknown (not logged in) */
  favorites: Set<number> | null
  /** why the favorites could not be loaded completely */
  favoritesError?: Error | null
  onToggleFavorite(translationId: number, favorite: boolean): Promise<void>
  onLogin(): void
  onClose(): void
  /** the recipe was added to the plan / the shopping list, so those tabs are out of date */
  onPlanChanged?(): void
  onShoppingChanged?(): void
}

/** One recipe in a side panel: servings, ingredients, steps, nutrients, reviews and the actions. */
export function RecipePanel({ recipeId, favorites, favoritesError, onToggleFavorite, onLogin, onClose, onPlanChanged, onShoppingChanged }: Props) {
  const [recipe, setRecipe] = useState<RecipeDetail | null>(null)
  const [error, setError] = useState<Error | null>(null)
  const [servings, setServings] = useState(2)
  const [reviews, setReviews] = useState<Review[] | null>(null)
  const [reviewsError, setReviewsError] = useState<Error | null>(null)
  const [day, setDay] = useState(today)
  const [slot, setSlot] = useState<PlanSlot>('dinner')
  const [note, setNote] = useState<string | null>(null)
  const [actionError, setActionError] = useState<Error | null>(null)
  const [busy, setBusy] = useState(false)
  const [reviewsLoading, setReviewsLoading] = useState(false)
  const recipeIdRef = useRef(recipeId)
  recipeIdRef.current = recipeId

  useEffect(() => {
    let live = true
    setRecipe(null)
    setError(null)
    setReviews(null)
    setReviewsError(null)
    setReviewsLoading(false)
    setActionError(null)
    setNote(null)
    kitchenApi.recipe(recipeId).then(
      (r) => {
        if (!live) return
        setRecipe(r)
        const base = r.servings.find((s) => s.id === r.default_serving_id) ?? r.servings[0]
        setServings(base?.amount ? Math.round(base.amount) : 2)
      },
      (e: Error) => live && setError(e),
    )
    return () => { live = false }
  }, [recipeId])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target
      const typing = t instanceof HTMLInputElement || t instanceof HTMLSelectElement || t instanceof HTMLTextAreaElement
      if (e.key === 'Escape' && !typing) onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const favorite = favorites === null || !recipe || recipe.translation_id === null ? null : favorites.has(recipe.translation_id)
  const serving = useMemo(
    () => recipe && (recipe.servings.find((s) => s.id === recipe.default_serving_id) ?? recipe.servings[0] ?? null),
    [recipe],
  )

  const act = async (work: () => Promise<string>) => {
    setBusy(true)
    setNote(null)
    setActionError(null)
    try {
      setNote(await work())
    } catch (e) {
      setActionError(e as Error)
    } finally {
      setBusy(false)
    }
  }

  const loadReviews = () => {
    const id = recipeId
    setReviewsError(null)
    setReviewsLoading(true)
    return kitchenApi.reviews(id).then(
      (p) => id === recipeIdRef.current && setReviews(p.reviews),
      (e: Error) => id === recipeIdRef.current && setReviewsError(e),
    ).finally(() => id === recipeIdRef.current && setReviewsLoading(false))
  }

  return (
    <aside className="kitchen-panel" role="dialog" aria-modal="true" aria-label={recipe?.name ?? 'Recipe'}>
      <header className="kitchen-panel-head">
        <h2>{recipe?.name ?? 'Recipe'}</h2>
        <button type="button" className="quiet" onClick={onClose}>Close</button>
      </header>
      <div className="kitchen-panel-body">
        {!recipe && !error && <p className="rail-empty" aria-busy="true">Fetching the recipe…</p>}
        <ErrorLine error={error} onLogin={onLogin} />
        {recipe && (
          <>
            <Pic src={recipe.image} alt={recipe.name} />
            <p className="run-note kitchen-meta">
              {[recipe.duration_min ? `${recipe.duration_min} min` : null, recipe.complexity, stars(recipe.rating) &&
                `${stars(recipe.rating)} (${recipe.rating_count})`].filter(Boolean).join(' · ')}
            </p>
            {recipe.description && <p className="kitchen-text">{recipe.description}</p>}

            <div className="kitchen-actions">
              <button type="button" className="quiet" disabled={busy || favorite === null || recipe.translation_id === null}
                aria-pressed={favorite === true}
                title={favorite === null ? 'Log in to use favorites' : undefined}
                onClick={() => recipe.translation_id !== null && act(async () => {
                  await onToggleFavorite(recipe.translation_id as number, !favorite)
                  return favorite ? 'Removed from favorites.' : 'Added to favorites.'
                })}>
                {favorite ? '★ Favorite' : '☆ Add to favorites'}
              </button>
              <button type="button" className="quiet" disabled={busy || !serving} onClick={() => act(async () => {
                const r = await kitchenApi.addRecipeToShopping(recipe.id, servings, serving?.id ?? null)
                onShoppingChanged?.()
                return `Added ${r.items.length} ${r.items.length === 1 ? 'item' : 'items'}.`
              })}>Add to shopping list</button>
            </div>
            <div className="kitchen-plan">
              <input type="date" aria-label="Day" value={day} onChange={(e) => setDay(e.target.value)} />
              <select aria-label="Meal" value={slot} onChange={(e) => setSlot(e.target.value as PlanSlot)}>
                {SLOTS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
              </select>
              <button type="button" className="quiet" disabled={busy || !day} onClick={() => act(async () => {
                await kitchenApi.addToPlan(day, slot, recipe.id, servings)
                onPlanChanged?.()
                return `Planned for ${day}.`
              })}>Add to plan</button>
            </div>
            {note && <p className="run-note" role="status">{note}</p>}
            <ErrorLine error={actionError ?? favoritesError ?? null} onLogin={onLogin} />

            {serving && (
              <section>
                <h3>Ingredients</h3>
                <div className="kitchen-servings">
                  <button type="button" className="quiet" aria-label="Fewer servings" disabled={servings <= 1}
                    onClick={() => setServings((n) => n - 1)}>−</button>
                  <span>{servings} {serving.unit || 'servings'}</span>
                  <button type="button" className="quiet" aria-label="More servings" disabled={servings >= 99}
                    onClick={() => setServings((n) => n + 1)}>+</button>
                </div>
                {serving.ingredient_groups.map((g, i) => (
                  <div key={i}>
                    {g.name && <h4>{g.name}</h4>}
                    <ul className="kitchen-ingredients">
                      {g.ingredients.map((ing, j) => {
                        const scaled = scaleAmount(ing.amount, serving.amount, servings)
                        return <li key={j}><span className="data">{[scaled ?? ing.amount, ing.unit].filter(Boolean).join(' ')}</span> {ing.name}</li>
                      })}
                    </ul>
                  </div>
                ))}
                <h3>Steps</h3>
                <ol className="kitchen-steps">
                  {serving.steps.map((s) => (
                    <li key={s.order}>
                      {s.title && <b>{s.title}</b>}
                      {formatStep(s) && <span className="kitchen-device data">{formatStep(s)}</span>}
                      <span>{s.text}</span>
                    </li>
                  ))}
                </ol>
              </section>
            )}

            {recipe.tips && <section><h3>Tips</h3><p className="kitchen-text">{recipe.tips}</p></section>}
            {recipe.nutrients.length > 0 && (
              <section>
                <h3>Nutrients</h3>
                <ul className="kitchen-nutrients">
                  {recipe.nutrients.map((n) => <li key={n.name}>{n.name} <span className="data">{n.amount} {n.unit}</span></li>)}
                </ul>
              </section>
            )}
            <section>
              <h3>Reviews</h3>
              {reviews === null && (
                <button type="button" className="quiet" disabled={reviewsLoading} onClick={() => void loadReviews()}>
                  {reviewsError ? 'Try again' : 'Show reviews'}
                </button>
              )}
              <ErrorLine error={reviewsError} />
              {reviews?.length === 0 && <p className="run-note">No reviews yet.</p>}
              <ul className="kitchen-reviews">
                {reviews?.map((r) => (
                  <li key={r.id}>
                    <b>{r.author}</b> <span className="run-note">{'★'.repeat(r.rating)} · {r.date}</span>
                    <p>{r.text}</p>
                  </li>
                ))}
              </ul>
            </section>
          </>
        )}
      </div>
    </aside>
  )
}
