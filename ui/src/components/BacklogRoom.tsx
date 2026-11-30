import { useCallback, useEffect, useState } from 'react'
import { backlogApi, BacklogError, runPrompt, shown, type Backlog, type BacklogItem } from '../lib/backlog'

type Props = {
  /** Open the run form with this prompt; the owner presses Run. */
  onStartRun(prompt: string): void
}

export function BacklogRoom({ onStartRun }: Props) {
  const [data, setData] = useState<Backlog | null>(null)
  const [error, setError] = useState<{ message: string; conflict: boolean } | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [category, setCategory] = useState<string | null>(null)
  const [showDone, setShowDone] = useState(false)
  const [editing, setEditing] = useState<number | null>(null)
  const [managing, setManaging] = useState(false)
  const [dragged, setDragged] = useState<number | null>(null)

  const load = useCallback(() => {
    backlogApi.get().then((d) => { setData(d); setError(null) },
      (e: Error) => setError({ message: e.message, conflict: false }))
  }, [])
  useEffect(load, [load])

  /** Every edit answers the fresh list; a 409 means Obsidian changed the file in between. */
  const act = async (work: () => Promise<Backlog>) => {
    setNotice(null)
    try {
      setData(await work())
      setError(null)
      return true
    } catch (e) {
      const conflict = e instanceof BacklogError && e.status === 409
      setError({ message: (e as Error).message, conflict })
      return false
    }
  }

  if (!data) {
    return (
      <div className="backlog">
        {error ? <p className="answer-error backlog-pad">{error.message}</p> : <p className="rail-empty backlog-pad">Reading Backlog.md…</p>}
      </div>
    )
  }

  const version = data.version
  const items = shown(data.items, category, showDone)
  const open = data.items.filter((i) => !i.done).length
  const position = (item: BacklogItem) => data.items.findIndex((i) => i.index === item.index)

  const toToday = async (item: BacklogItem) => {
    try {
      const result = await backlogApi.today(item.index)
      const day = result.note.replace(/^Daily Notes\//, '').replace(/\.md$/, '')
      setNotice(result.skipped ? `Already in ${day}.` : `Added to ${day}.`)
      setError(null)
    } catch (e) {
      setError({ message: (e as Error).message, conflict: false })
    }
  }

  return (
    <div className="backlog">
      <header className="skills-head backlog-head">
        <h1 className="backlog-title">Backlog</h1>
        <p className="run-meta">{open} open, {data.items.length - open} done · {data.file} in your vault</p>
      </header>

      <div className="backlog-body">
        <AddForm categories={data.categories} fallback={category ?? data.default}
          onAdd={(text, cat, notes) => act(() => backlogApi.add(version, text, cat, notes))} />

        <div className="backlog-filters">
          <div className="runs-tabs" role="tablist" aria-label="Category">
            <button type="button" role="tab" aria-selected={category === null} onClick={() => setCategory(null)}>All</button>
            {data.categories.map((c) => (
              <button key={c} type="button" role="tab" aria-selected={category === c} onClick={() => setCategory(c)}>{c}</button>
            ))}
          </div>
          <label className="backlog-check">
            <input type="checkbox" checked={showDone} onChange={(e) => setShowDone(e.target.checked)} /> Show done
          </label>
          <button type="button" className="quiet" aria-expanded={managing} onClick={() => setManaging(!managing)}>
            Categories
          </button>
        </div>

        {managing && (
          <Categories categories={data.categories}
            onAdd={(name) => act(() => backlogApi.addCategory(name))}
            onRemove={(name) => act(() => backlogApi.removeCategory(name))} />
        )}

        {error && (
          <p className="answer-error" role="alert">
            {error.message}{' '}
            {error.conflict && <button type="button" className="quiet" onClick={load}>Reload</button>}
          </p>
        )}
        {notice && <p className="backlog-notice" role="status">{notice}</p>}

        {items.length === 0 ? (
          <p className="rail-empty">
            {data.items.length === 0 ? 'Nothing in the backlog yet. Add the first item above.'
              : showDone ? 'Nothing in this category.' : 'Nothing open here. Tick Show done to see finished items.'}
          </p>
        ) : (
          <ol className="backlog-list">
            {items.map((item) => {
              const at = position(item)
              return (
                <li key={item.index} data-done={item.done} data-dragging={dragged === item.index}
                  draggable={editing === null}
                  onDragStart={(e) => { setDragged(item.index); e.dataTransfer.effectAllowed = 'move' }}
                  onDragEnd={() => setDragged(null)}
                  onDragOver={(e) => { if (dragged !== null) e.preventDefault() }}
                  onDrop={(e) => {
                    e.preventDefault()
                    if (dragged !== null && dragged !== item.index) void act(() => backlogApi.move(version, dragged, 'to', at))
                    setDragged(null)
                  }}>
                  {editing === item.index ? (
                    <EditForm item={item} categories={data.categories}
                      onSave={async (patch) => { if (await act(() => backlogApi.update(version, item.index, patch))) setEditing(null) }}
                      onCancel={() => setEditing(null)} />
                  ) : (
                    <Row item={item} isDefault={item.category === data.default}
                      first={at === 0} last={at === data.items.length - 1}
                      onTick={() => act(() => backlogApi.update(version, item.index, { done: !item.done }))}
                      onEdit={() => setEditing(item.index)}
                      onMove={(direction) => act(() => backlogApi.move(version, item.index, direction))}
                      onToday={() => toToday(item)}
                      onRun={() => onStartRun(runPrompt(item))}
                      onDelete={() => act(() => backlogApi.remove(version, item.index))} />
                  )}
                </li>
              )
            })}
          </ol>
        )}
      </div>
    </div>
  )
}

type RowProps = {
  item: BacklogItem
  isDefault: boolean
  first: boolean
  last: boolean
  onTick(): void
  onEdit(): void
  onMove(direction: 'up' | 'down' | 'top'): void
  onToday(): void
  onRun(): void
  onDelete(): void
}

function Row({ item, isDefault, first, last, onTick, onEdit, onMove, onToday, onRun, onDelete }: RowProps) {
  const [confirming, setConfirming] = useState(false)
  return (
    <div className="backlog-row"
      onKeyDown={(e) => {
        if (!e.altKey) return
        if (e.key === 'ArrowUp' && !first) { e.preventDefault(); onMove('up') }
        if (e.key === 'ArrowDown' && !last) { e.preventDefault(); onMove('down') }
      }}>
      <input type="checkbox" checked={item.done} onChange={onTick} aria-label={item.done ? `Mark "${item.text}" open` : `Mark "${item.text}" done`} />
      <div className="backlog-text">
        <button type="button" className="backlog-title-button" onClick={onEdit} title="Edit">{item.text}</button>
        <p className="backlog-meta">
          {!isDefault && <span className="backlog-cat">{item.category}</span>}
          {item.jira && <span className="backlog-jira">{item.jira}</span>}
          {item.notes && <span className="backlog-notes">{item.notes.split('\n')[0]}</span>}
        </p>
      </div>
      <div className="backlog-actions">
        <button type="button" className="quiet" onClick={onToday} disabled={item.done}>Add to today</button>
        <button type="button" className="quiet" onClick={onRun}>Start a run</button>
        <button type="button" className="quiet backlog-icon" aria-label={`Move "${item.text}" up`} title="Move up (Alt+↑)" disabled={first} onClick={() => onMove('up')}>↑</button>
        <button type="button" className="quiet backlog-icon" aria-label={`Move "${item.text}" down`} title="Move down (Alt+↓)" disabled={last} onClick={() => onMove('down')}>↓</button>
        <button type="button" className="quiet backlog-icon" aria-label={`Move "${item.text}" to the top`} title="Move to the top" disabled={first} onClick={() => onMove('top')}>⤒</button>
        {confirming ? (
          <>
            <button type="button" className="quiet backlog-danger" onClick={onDelete}>Delete</button>
            <button type="button" className="quiet" onClick={() => setConfirming(false)}>Keep</button>
          </>
        ) : (
          <button type="button" className="quiet backlog-icon" aria-label={`Delete "${item.text}"`} title="Delete" onClick={() => setConfirming(true)}>×</button>
        )}
      </div>
    </div>
  )
}

function AddForm({ categories, fallback, onAdd }: {
  categories: string[]; fallback: string; onAdd(text: string, category: string, notes: string): Promise<boolean>
}) {
  const [text, setText] = useState('')
  const [notes, setNotes] = useState('')
  const [withNotes, setWithNotes] = useState(false)
  const [chosen, setChosen] = useState<string | null>(null)
  const category = chosen ?? fallback
  return (
    <form className="backlog-add" onSubmit={async (e) => {
      e.preventDefault()
      if (!text.trim()) return
      if (await onAdd(text.trim(), category, notes)) { setText(''); setNotes(''); setWithNotes(false) }
    }}>
      <label className="visually-hidden" htmlFor="backlog-new">New backlog item</label>
      <input id="backlog-new" value={text} maxLength={500} placeholder="Add something for later" onChange={(e) => setText(e.target.value)} />
      <label className="visually-hidden" htmlFor="backlog-cat">Category</label>
      <select id="backlog-cat" value={category} onChange={(e) => setChosen(e.target.value)}>
        {categories.map((c) => <option key={c} value={c}>{c}</option>)}
      </select>
      <button type="button" className="quiet" aria-expanded={withNotes} onClick={() => setWithNotes(!withNotes)}>Notes</button>
      <button type="submit" className="composer-send" disabled={!text.trim()}>Add</button>
      {withNotes && (
        <textarea className="backlog-notes-input" rows={3} value={notes} placeholder="Notes (kept as indented lines under the item)"
          aria-label="Notes" onChange={(e) => setNotes(e.target.value)} />
      )}
    </form>
  )
}

function EditForm({ item, categories, onSave, onCancel }: {
  item: BacklogItem; categories: string[]
  onSave(patch: { text: string; notes: string; category: string }): void; onCancel(): void
}) {
  const [text, setText] = useState(item.text)
  const [notes, setNotes] = useState(item.notes ?? '')
  const [category, setCategory] = useState(item.category)
  const options = categories.includes(category) ? categories : [...categories, category]
  return (
    <form className="backlog-edit" onSubmit={(e) => { e.preventDefault(); if (text.trim()) onSave({ text: text.trim(), notes, category }) }}
      onKeyDown={(e) => { if (e.key === 'Escape') onCancel() }}>
      <input aria-label="Item text" value={text} maxLength={500} autoFocus onChange={(e) => setText(e.target.value)} />
      <select aria-label="Category" value={category} onChange={(e) => setCategory(e.target.value)}>
        {options.map((c) => <option key={c} value={c}>{c}</option>)}
      </select>
      <textarea aria-label="Notes" rows={3} value={notes} placeholder="Notes" onChange={(e) => setNotes(e.target.value)} />
      <div className="run-actions">
        <button type="submit" className="composer-send" disabled={!text.trim()}>Save</button>
        <button type="button" className="quiet" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  )
}

function Categories({ categories, onAdd, onRemove }: {
  categories: string[]; onAdd(name: string): Promise<boolean>; onRemove(name: string): void
}) {
  const [name, setName] = useState('')
  return (
    <section className="backlog-categories" aria-label="Categories">
      <ul>
        {categories.map((c) => (
          <li key={c}>
            {c}
            <button type="button" className="quiet backlog-icon" aria-label={`Remove category ${c}`} title="Remove"
              disabled={categories.length <= 1} onClick={() => onRemove(c)}>×</button>
          </li>
        ))}
      </ul>
      <form onSubmit={async (e) => { e.preventDefault(); if (name.trim() && (await onAdd(name.trim()))) setName('') }}>
        <input aria-label="New category" value={name} maxLength={40} placeholder="New category" onChange={(e) => setName(e.target.value)} />
        <button type="submit" className="quiet" disabled={!name.trim()}>Add category</button>
      </form>
    </section>
  )
}
