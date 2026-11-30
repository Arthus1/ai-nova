import { useCallback, useEffect, useRef, useState } from 'react'
import { kitchenApi, shoppingAmount, sourcesNote, type ShoppingLine } from '../lib/kitchen'
import { ErrorLine } from './RecipePanel'

type Props = {
  /** changes when a recipe was added elsewhere, so the list is fetched again */
  version: number
  onLogin(): void
}

/** The shopping list: what is left to buy first, what is in the basket below. */
export function KitchenShopping({ version, onLogin }: Props) {
  const [items, setItems] = useState<ShoppingLine[] | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<Error | null>(null)
  const [actionError, setActionError] = useState<Error | null>(null)
  const [text, setText] = useState('')
  const [amount, setAmount] = useState('')
  const [unit, setUnit] = useState('')
  const [busy, setBusy] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const seq = useRef(0)
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])

  const load = useCallback(() => {
    const mine = ++seq.current
    setLoading(true)
    setError(null)
    kitchenApi.shopping().then(
      (r) => mine === seq.current && setItems(r.items),
      (e: Error) => mine === seq.current && setError(e),
    ).finally(() => mine === seq.current && setLoading(false))
  }, [])
  useEffect(() => { load() }, [load, version])

  const act = async (work: () => Promise<unknown>): Promise<boolean> => {
    setBusy(true)
    setActionError(null)
    try {
      await work()
      load()
      return true
    } catch (e) {
      if (mounted.current) setActionError(e as Error)
      return false
    } finally {
      if (mounted.current) setBusy(false)
    }
  }

  const add = async (e: React.FormEvent) => {
    e.preventDefault()
    const value = amount.trim().replace(',', '.')
    const n = value === '' ? null : Number(value)
    if (n !== null && !Number.isFinite(n)) { setActionError(new Error('The amount must be a number.')); return }
    if (await act(() => kitchenApi.addItem(text.trim(), n, unit.trim()))) { setText(''); setAmount(''); setUnit('') }
  }

  const open = items?.filter((i) => !i.checked) ?? []
  const done = items?.filter((i) => i.checked) ?? []
  const row = (l: ShoppingLine) => (
    <li key={l.id} className="shopping-line">
      <label>
        <input type="checkbox" checked={l.checked} disabled={busy} onChange={(e) => void act(() => kitchenApi.checkItem(l.id, e.target.checked))} />
        <span className="data shopping-amount">{shoppingAmount(l)}</span> <span className="shopping-item">{l.item}</span>
        {sourcesNote(l) && <span className="shopping-sources">{sourcesNote(l)}</span>}
      </label>
      <button type="button" className="quiet" aria-label={`Remove ${l.item}`} disabled={busy} onClick={() => void act(() => kitchenApi.removeItem(l.id))}>×</button>
    </li>
  )

  return (
    <section className="shopping" aria-label="Shopping list">
      <form className="shopping-add" onSubmit={(e) => void add(e)}>
        <label className="visually-hidden" htmlFor="shopping-item">Item</label>
        <input id="shopping-item" className="editor-grow" placeholder="Add an item" value={text} autoComplete="off" onChange={(e) => setText(e.target.value)} />
        <input aria-label="Amount" className="editor-amount" placeholder="Amount" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} />
        <input aria-label="Unit" className="editor-unit" placeholder="Unit" value={unit} onChange={(e) => setUnit(e.target.value)} />
        <button type="submit" className="composer-send" disabled={busy || !text.trim()}>Add</button>
      </form>
      {confirming ? (
        <p className="run-note" role="alert">
          Remove all {items?.length ?? 0} items?{' '}
          <button type="button" className="quiet" disabled={busy} onClick={() => void act(() => kitchenApi.clearShopping()).then(() => mounted.current && setConfirming(false))}>Confirm</button>{' '}
          <button type="button" className="quiet" disabled={busy} onClick={() => setConfirming(false)}>Cancel</button>
        </p>
      ) : (
        <button type="button" className="quiet" disabled={busy || !items || items.length === 0} onClick={() => setConfirming(true)}>Clear list</button>
      )}
      <ErrorLine error={actionError} onLogin={onLogin} />
      <ErrorLine error={error} onLogin={onLogin} />
      {error && <button type="button" className="quiet" disabled={loading} onClick={load}>Retry</button>}
      {!items && loading && <p className="rail-empty" aria-busy="true">Loading the list…</p>}
      {items && items.length === 0 && <p className="run-note">The list is empty. Add an item, or add a recipe's ingredients from its page.</p>}
      {open.length > 0 && <><h3>To buy ({open.length})</h3><ul className="shopping-list">{open.map(row)}</ul></>}
      {done.length > 0 && (
        <>
          <h3>In the basket ({done.length})</h3>
          <ul className="shopping-list shopping-done">{done.map(row)}</ul>
          <button type="button" className="quiet" disabled={busy} onClick={() => void act(() => kitchenApi.clearChecked())}>Clear checked</button>
        </>
      )}
    </section>
  )
}
