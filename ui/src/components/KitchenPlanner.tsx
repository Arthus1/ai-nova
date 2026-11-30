import { useCallback, useEffect, useRef, useState } from 'react'
import { addDays, isoDate, kitchenApi, parseIsoDate, weekLabel, weekStart, type PlanEntry, type PlanSlot, type PlanWeek } from '../lib/kitchen'
import { ErrorLine } from './RecipePanel'

const SLOTS: [PlanSlot, string][] = [['breakfast', 'Breakfast'], ['lunch', 'Lunch'], ['dinner', 'Dinner'], ['snack', 'Snack']]
const DAY = new Intl.DateTimeFormat('en-GB', { weekday: 'short', day: 'numeric', month: 'short' })

type Props = {
  /** changes when a recipe was planned elsewhere, so the week is fetched again */
  version: number
  onOpenRecipe(id: number): void
  onLogin(): void
  /** the shopping list received recipes */
  onShoppingChanged(): void
}

/** The week as a grid: seven days, each with breakfast, lunch, dinner and snack. */
export function KitchenPlanner({ version, onOpenRecipe, onLogin, onShoppingChanged }: Props) {
  const [start, setStart] = useState(() => isoDate(weekStart(new Date())))
  const [week, setWeek] = useState<PlanWeek | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<Error | null>(null)
  const [actionError, setActionError] = useState<Error | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const seq = useRef(0)
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])

  const load = useCallback(() => {
    const mine = ++seq.current
    setLoading(true)
    setError(null)
    kitchenApi.plan(start, 7).then(
      (w) => mine === seq.current && setWeek(w),
      (e: Error) => mine === seq.current && setError(e),
    ).finally(() => mine === seq.current && setLoading(false))
  }, [start])
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { load() }, [load, version])

  const shift = (days: number) => { setConfirming(false); setWeek(null); setNote(null); setActionError(null); setStart(isoDate(addDays(parseIsoDate(start), days))) }
  const days = Array.from({ length: 7 }, (_, i) => isoDate(addDays(parseIsoDate(start), i)))
  const entries = week && week.start === start ? week.entries : []

  const remove = async (entry: PlanEntry) => {
    if (busy) return
    setBusy(true)
    setActionError(null)
    try {
      await kitchenApi.removeFromPlan(entry.id)
      load()
    } catch (e) {
      if (mounted.current) setActionError(e as Error)
    } finally {
      if (mounted.current) setBusy(false)
    }
  }

  const clearWeek = async () => {
    if (busy) return
    setBusy(true)
    setActionError(null)
    setNote(null)
    try {
      await kitchenApi.clearPlan(start, 7)
      if (mounted.current) { setConfirming(false); load() }
    } catch (e) {
      if (mounted.current) setActionError(e as Error)
    } finally {
      if (mounted.current) setBusy(false)
    }
  }

  // one request per entry, in order; the first failure stops the rest and is shown
  const addWeek = async () => {
    setBusy(true)
    setActionError(null)
    setNote(null)
    let done = 0
    try {
      for (const entry of entries) {
        if (!mounted.current) return
        setNote(`Adding ${done + 1} of ${entries.length}…`)
        await kitchenApi.addRecipeToShopping(entry.recipe_id, entry.servings)
        done++
      }
      if (mounted.current) setNote(`Added ${done} ${done === 1 ? 'recipe' : 'recipes'} to the shopping list.`)
    } catch (e) {
      if (mounted.current) {
        setActionError(e as Error)
        setNote(`Stopped after ${done} of ${entries.length}.`)
      }
    } finally {
      if (done > 0) onShoppingChanged()
      if (mounted.current) setBusy(false)
    }
  }

  return (
    <section className="planner" aria-label="Planner">
      <div className="planner-nav">
        <button type="button" className="quiet" onClick={() => shift(-7)}>← Previous week</button>
        <span className="data" aria-live="polite">{DAY.format(parseIsoDate(days[0]))} – {DAY.format(parseIsoDate(days[6]))}</span>
        <button type="button" className="quiet" onClick={() => shift(7)}>Next week →</button>
        <button type="button" className="quiet" onClick={() => { const now = isoDate(weekStart(new Date())); if (now === start) load(); else { setConfirming(false); setWeek(null); setStart(now) } }}>This week</button>
        <button type="button" className="quiet" disabled={busy || entries.length === 0} onClick={() => void addWeek()}>
          Add week to shopping list
        </button>
        {!confirming && (
          <button type="button" className="quiet" disabled={busy || entries.length === 0} onClick={() => setConfirming(true)}>Clear week</button>
        )}
      </div>
      {confirming && (
        <p className="run-note" role="alert">
          Remove all {entries.length} {entries.length === 1 ? 'entry' : 'entries'} for {weekLabel(parseIsoDate(start))}?{' '}
          <button type="button" className="quiet" disabled={busy} onClick={() => void clearWeek()}>Confirm</button>{' '}
          <button type="button" className="quiet" disabled={busy} onClick={() => setConfirming(false)}>Cancel</button>
        </p>
      )}
      {note && <p className="run-note" role="status">{note}</p>}
      <ErrorLine error={actionError} onLogin={onLogin} />
      <ErrorLine error={error} onLogin={onLogin} />
      {error && <button type="button" className="quiet" disabled={loading} onClick={load}>Retry</button>}
      {!week && loading && <p className="rail-empty" aria-busy="true">Loading the week…</p>}
      <div className="planner-week" aria-busy={loading}>
        {days.map((day) => (
          <div key={day} className="planner-day">
            <h3>{DAY.format(parseIsoDate(day))}</h3>
            {SLOTS.map(([slot, label]) => {
              const here = entries.filter((e) => e.day === day && e.slot === slot)
              return (
                <div key={slot} className="planner-slot">
                  <span className="run-note">{label}</span>
                  {here.map((e) => (
                    <div key={e.id} className="planner-entry">
                      <button type="button" className="planner-name" onClick={() => onOpenRecipe(e.recipe_id)}>{e.name}</button>
                      <span className="run-note">{e.servings}×</span>
                      <button type="button" className="quiet" aria-label={`Remove ${e.name} from ${label} on ${day}`} disabled={busy} onClick={() => void remove(e)}>×</button>
                    </div>
                  ))}
                </div>
              )
            })}
          </div>
        ))}
      </div>
    </section>
  )
}
