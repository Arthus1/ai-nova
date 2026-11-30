import { useEffect, useRef, useState } from 'react'
import {
  detailToForm, editToPayload, emptyForm, emptyIngredient, emptyStep, formatStep, kitchenApi, photoProblem,
  type CreationOptions, type FormGroup, type FormIngredient, type FormStep, type IngredientHit, type ProgramSpec,
  type RecipeForm,
} from '../lib/kitchen'
import { ErrorLine } from './RecipePanel'

const FIELD_LABELS: Record<string, string> = {
  temperature_celsius: 'Temp. (°C)', speed: 'Speed', time_seconds: 'Time (m:ss)', weight_grams: 'Weight (g)',
  reverse: 'Reverse', egg_size: 'Egg size', egg_texture: 'Texture', cleaning_duration: 'Duration', ramp_steps: 'Speed levels',
}

type Photo = { name: string; data: string; mime: string }
type Confirm = 'private' | 'public' | null

function readBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result).split(',')[1] ?? '')
    reader.onerror = () => reject(new Error('The file could not be read.'))
    reader.readAsDataURL(file)
  })
}

function IngredientRow({ ing, units, onChange, onRemove }: {
  ing: FormIngredient; units: string[]; onChange(next: FormIngredient): void; onRemove(): void
}) {
  const [hits, setHits] = useState<IngredientHit[]>([])
  const [searchError, setSearchError] = useState<Error | null>(null)
  const seq = useRef(0)
  const timer = useRef<number | null>(null)
  useEffect(() => () => { if (timer.current !== null) window.clearTimeout(timer.current) }, [])

  const type = (name: string) => {
    onChange({ ...ing, name, ingredient_id: null })
    if (timer.current !== null) window.clearTimeout(timer.current)
    const mine = ++seq.current
    if (name.trim().length < 2) { setHits([]); return }
    timer.current = window.setTimeout(() => {
      kitchenApi.ingredients(name.trim()).then(
        (h) => { if (mine === seq.current) { setHits(h); setSearchError(null) } },
        (e: Error) => { if (mine === seq.current) setSearchError(e) },
      )
    }, 300)
  }
  const pick = (hit: IngredientHit) => {
    seq.current++
    setHits([])
    onChange({ ...ing, name: hit.name, ingredient_id: hit.id, unit: ing.unit || hit.unit || '' })
  }

  return (
    <li className="editor-ingredient">
      <div className="editor-row">
        <input aria-label="Amount" className="editor-amount" value={ing.amount} inputMode="decimal"
          onChange={(e) => onChange({ ...ing, amount: e.target.value })} />
        <input aria-label="Unit" className="editor-unit" list="editor-units" value={ing.unit}
          onChange={(e) => onChange({ ...ing, unit: e.target.value })} />
        <input aria-label="Ingredient" className="editor-grow" value={ing.name} autoComplete="off"
          onChange={(e) => type(e.target.value)} />
        <button type="button" className="quiet" aria-label="Remove ingredient" onClick={onRemove}>×</button>
      </div>
      {ing.ingredient_id !== null && <span className="run-note">Linked to the ingredient list.</span>}
      {searchError && <span className="run-note" role="alert">{searchError.message}</span>}
      {hits.length > 0 && (
        <ul className="editor-hits" aria-label="Matching ingredients">
          {hits.map((h, i) => (
            <li key={`${h.id}-${i}`}><button type="button" className="quiet" onClick={() => pick(h)}>{h.name}{h.unit ? ` (${h.unit})` : ''}</button></li>
          ))}
        </ul>
      )}
      <datalist id="editor-units">{units.map((u) => <option key={u} value={u} />)}</datalist>
    </li>
  )
}

function StepFields({ step, program, onChange }: { step: FormStep; program: ProgramSpec | undefined; onChange(next: Partial<FormStep>): void }) {
  if (!program) return null
  const pick = (field: 'egg_size' | 'egg_texture' | 'cleaning_duration', values: string[] | undefined) => (
    <label key={field}>{FIELD_LABELS[field]}
      <select value={step[field]} onChange={(e) => onChange({ [field]: e.target.value })}>
        <option value="">—</option>
        {(values ?? []).map((v) => <option key={v} value={v}>{v.replace(/_/g, ' ')}</option>)}
      </select>
    </label>
  )
  return (
    <div className="editor-device">
      {program.fields.map((f) => {
        if (f === 'temperature_celsius') return <label key={f}>{FIELD_LABELS[f]}<input inputMode="decimal" value={step.temperature} onChange={(e) => onChange({ temperature: e.target.value })} /></label>
        if (f === 'speed') return <label key={f}>{FIELD_LABELS[f]}<input inputMode="decimal" value={step.speed} onChange={(e) => onChange({ speed: e.target.value })} /></label>
        if (f === 'time_seconds') return <label key={f}>{FIELD_LABELS[f]}<input placeholder="10:00" value={step.time} onChange={(e) => onChange({ time: e.target.value })} /></label>
        if (f === 'weight_grams') return <label key={f}>{FIELD_LABELS[f]}<input inputMode="decimal" value={step.weight} onChange={(e) => onChange({ weight: e.target.value })} /></label>
        if (f === 'reverse') return <label key={f} className="editor-check"><input type="checkbox" checked={step.reverse} onChange={(e) => onChange({ reverse: e.target.checked })} />{FIELD_LABELS[f]}</label>
        if (f === 'egg_size') return pick('egg_size', program.options?.egg_sizes)
        if (f === 'egg_texture') return pick('egg_texture', program.options?.egg_textures)
        if (f === 'cleaning_duration') return pick('cleaning_duration', program.options?.cleaning_durations)
        if (f === 'ramp_steps') {
          return (
            <fieldset key={f} className="editor-ramp">
              <legend>{FIELD_LABELS[f]}</legend>
              {step.ramp.map((r, i) => (
                <div key={i} className="editor-row">
                  <input aria-label={`Level ${i + 1} speed`} placeholder="Speed" inputMode="decimal" value={r.speed}
                    onChange={(e) => onChange({ ramp: step.ramp.map((x, j) => (j === i ? { ...x, speed: e.target.value } : x)) })} />
                  <input aria-label={`Level ${i + 1} time`} placeholder="0:10" value={r.time}
                    onChange={(e) => onChange({ ramp: step.ramp.map((x, j) => (j === i ? { ...x, time: e.target.value } : x)) })} />
                  <button type="button" className="quiet" aria-label={`Remove level ${i + 1}`}
                    onClick={() => onChange({ ramp: step.ramp.filter((_, j) => j !== i) })}>×</button>
                </div>
              ))}
              <button type="button" className="quiet" onClick={() => onChange({ ramp: [...step.ramp, { speed: '', time: '' }] })}>Add level</button>
            </fieldset>
          )
        }
        return null
      })}
    </div>
  )
}

type Props = {
  /** the recipe to edit, or null for a new one */
  recipeId: number | null
  onLogin(): void
  onClose(): void
  /** a recipe was created, changed or published: the list behind the editor is out of date */
  onChanged(): void
}

/** The editor for one of my recipes: fields that save a draft, or saves and then publishes (each after a confirm). */
export function RecipeEditor({ recipeId, onLogin, onClose, onChanged }: Props) {
  const [id, setId] = useState<number | null>(recipeId)
  const [options, setOptions] = useState<CreationOptions | null>(null)
  const [form, setForm] = useState<RecipeForm | null>(recipeId === null ? emptyForm : null)
  // the form as loaded: fields are sent only when they differ from it, and `keep` indexes refer to it
  const [initial, setInitial] = useState<RecipeForm | null>(null)
  const [loadError, setLoadError] = useState<Error | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [photo, setPhoto] = useState<Photo | null>(null)
  const [photoError, setPhotoError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState<Confirm>(null)
  const [note, setNote] = useState<string | null>(null)
  const [error, setError] = useState<Error | null>(null)
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])

  // loads again after every save, so kept-step indexes and the initial values match what the recipe now is
  useEffect(() => {
    let live = true
    setLoadError(null)
    if (id !== null) setForm(null)
    const work = async () => {
      const opts = await kitchenApi.creationOptions()
      const recipe = id === null ? null : await kitchenApi.myRecipe(id)
      if (!live) return
      setOptions(opts)
      if (recipe) {
        const loaded = detailToForm(recipe, opts)
        setForm(loaded)
        setInitial(loaded)
      }
    }
    work().catch((e: Error) => live && setLoadError(e))
    return () => { live = false }
  }, [id, attempt])

  const set = (patch: Partial<RecipeForm>) => setForm((f) => f && { ...f, ...patch })
  const setGroups = (groups: FormGroup[]) => set({ groups, groupsDirty: true })
  const setSteps = (steps: FormStep[]) => set({ steps, stepsDirty: true })
  const program = (pid: string) => options?.programs.find((p) => p.id === pid)

  const choosePhoto = async (file: File | undefined) => {
    setPhotoError(null)
    if (!file) return
    const problem = photoProblem(file)
    if (problem) { setPhoto(null); setPhotoError(problem); return }
    try {
      const data = await readBase64(file)
      if (mounted.current) setPhoto({ name: file.name, data, mime: file.type })
    } catch (e) {
      if (mounted.current) setPhotoError((e as Error).message)
    }
  }

  /** Save the form (create or change), then the chosen photo; returns the recipe id. */
  const save = async (): Promise<{ target: number; changed: boolean }> => {
    if (!form) throw new Error('Nothing to save.')
    if (!form.name.trim()) throw new Error('Give the recipe a name first.')
    const payload = editToPayload(form, id === null ? null : initial)
    let target = id
    let wrote = false
    try {
      if (target === null) {
        target = (await kitchenApi.createRecipe(payload)).id
        wrote = true
      } else if (Object.keys(payload).length > 0) {
        await kitchenApi.editRecipe(target, payload)
        wrote = true
      }
      if (wrote) onChanged()
      if (photo) {
        await kitchenApi.uploadPhoto(target, photo.data, photo.mime)
        wrote = true
        if (mounted.current) setPhoto(null)
      }
    } finally {
      // whatever got written, show the recipe as it now is (a created recipe gets its id, which also reloads)
      if (mounted.current && target !== null && (wrote || target !== id)) {
        if (target === id) setAttempt((n) => n + 1)
        else setId(target)
      }
    }
    const changed = wrote
    return { target, changed }
  }

  const run = async (publish: 'private' | 'public' | null) => {
    setBusy(true)
    setError(null)
    setNote(null)
    setConfirm(null)
    try {
      const { target, changed } = await save()
      if (publish) {
        await kitchenApi.publish(target, publish === 'public')
        onChanged()
        if (mounted.current) setNote(publish === 'public' ? 'Submitted for review.' : 'Published privately.')
      } else if (mounted.current) setNote(changed ? 'Draft saved.' : 'Nothing to change.')
    } catch (e) {
      if (mounted.current) setError(e as Error)
    } finally {
      if (mounted.current) setBusy(false)
    }
  }

  const title = recipeId === null && id === null ? 'New recipe' : form?.name || 'Recipe'

  return (
    <aside className="kitchen-panel kitchen-editor" role="dialog" aria-modal="true" aria-label="Recipe editor">
      <header className="kitchen-panel-head">
        <h2>{title}</h2>
        <button type="button" className="quiet" onClick={onClose}>Close</button>
      </header>
      <div className="kitchen-panel-body">
        {!form && !loadError && <p className="rail-empty" aria-busy="true">Opening the editor…</p>}
        <ErrorLine error={loadError} onLogin={onLogin} />
        {loadError && <button type="button" className="quiet" onClick={() => setAttempt((n) => n + 1)}>Retry</button>}
        {form && options && (
          // a div, not a <form>: Enter in a field must never save to Lidl; only the Save button does
          <div className="editor">
            <label>Name<input value={form.name} onChange={(e) => set({ name: e.target.value })} /></label>
            <label>Description<textarea rows={3} value={form.description} onChange={(e) => set({ description: e.target.value })} /></label>
            <label>Tips<textarea rows={2} value={form.tips} onChange={(e) => set({ tips: e.target.value })} /></label>

            <div className="editor-grid">
              <label>Complexity
                <select value={form.complexity ?? ''} onChange={(e) => set({ complexity: e.target.value ? Number(e.target.value) : null })}>
                  <option value="">—</option>
                  {options.complexity_levels.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                </select>
              </label>
              <label>Total time (min)<input inputMode="numeric" value={form.duration_min} onChange={(e) => set({ duration_min: e.target.value })} /></label>
              <label>Prep time (min)<input inputMode="numeric" value={form.prep_min} onChange={(e) => set({ prep_min: e.target.value })} /></label>
              <label>Servings<input inputMode="decimal" value={form.servings} onChange={(e) => set({ servings: e.target.value })} /></label>
              <label>Serving unit
                <input list="editor-serving-units" value={form.serving_unit} onChange={(e) => set({ serving_unit: e.target.value })} />
                <datalist id="editor-serving-units">{options.serving_units.map((u) => <option key={u} value={u} />)}</datalist>
              </label>
            </div>

            <fieldset>
              <legend>Categories</legend>
              <div className="kitchen-chips">
                {options.categories.map((c) => (
                  <button key={c.id} type="button" className="kitchen-chip" aria-pressed={form.category_ids.includes(c.id)}
                    onClick={() => set({ category_ids: form.category_ids.includes(c.id) ? form.category_ids.filter((x) => x !== c.id) : [...form.category_ids, c.id] })}>
                    {c.name}
                  </button>
                ))}
              </div>
            </fieldset>

            <fieldset>
              <legend>Ingredients</legend>
              {form.groups.map((g, gi) => (
                <div key={gi} className="editor-group">
                  <div className="editor-row">
                    <input aria-label="Group name" className="editor-grow" placeholder="Group (optional)" value={g.name}
                      onChange={(e) => setGroups(form.groups.map((x, j) => (j === gi ? { ...x, name: e.target.value } : x)))} />
                    <button type="button" className="quiet" aria-label="Remove group" onClick={() => setGroups(form.groups.filter((_, j) => j !== gi))}>×</button>
                  </div>
                  <ul className="editor-list">
                    {g.ingredients.map((ing, ii) => (
                      <IngredientRow key={ii} ing={ing} units={options.ingredient_units.map((u) => u.name)}
                        onChange={(next) => setGroups(form.groups.map((x, j) => (j === gi ? { ...x, ingredients: x.ingredients.map((y, k) => (k === ii ? next : y)) } : x)))}
                        onRemove={() => setGroups(form.groups.map((x, j) => (j === gi ? { ...x, ingredients: x.ingredients.filter((_, k) => k !== ii) } : x)))} />
                    ))}
                  </ul>
                  <button type="button" className="quiet"
                    onClick={() => setGroups(form.groups.map((x, j) => (j === gi ? { ...x, ingredients: [...x.ingredients, emptyIngredient()] } : x)))}>Add ingredient</button>
                </div>
              ))}
              <button type="button" className="quiet" onClick={() => setGroups([...form.groups, { name: '', ingredients: [emptyIngredient()] }])}>Add group</button>
            </fieldset>

            <fieldset>
              <legend>Steps</legend>
              <ol className="editor-steps">
                {form.steps.map((s, si) => {
                  const change = (patch: Partial<FormStep>) => setSteps(form.steps.map((x, j) => (j === si ? { ...x, ...patch } : x)))
                  return (
                    <li key={si}>
                      <input aria-label={`Step ${si + 1} title`} placeholder="Title (optional)" value={s.title} onChange={(e) => change({ title: e.target.value })} />
                      <textarea aria-label={`Step ${si + 1} text`} rows={2} value={s.text} onChange={(e) => change({ text: e.target.value })} />
                      {s.keep !== null ? (
                        <div className="editor-kept">
                          <span className="kitchen-device data">{formatStep({ device: s.device }) || 'No device program'}</span>
                          {s.device && program(s.device.mode ?? '') && (
                            <button type="button" className="quiet" onClick={() => change({ keep: null })}>Change program</button>
                          )}
                        </div>
                      ) : (<>
                      <label>Program
                        <select value={s.program} onChange={(e) => change({ ...emptyStep(), title: s.title, text: s.text, program: e.target.value, ramp: e.target.value === 'ramp' ? [{ speed: '', time: '' }, { speed: '', time: '' }] : [] })}>
                          <option value="">No device program</option>
                          {options.programs.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
                        </select>
                      </label>
                      <StepFields step={s} program={program(s.program)} onChange={change} />
                      </>)}
                      <button type="button" className="quiet" onClick={() => setSteps(form.steps.filter((_, j) => j !== si))}>Remove step</button>
                    </li>
                  )
                })}
              </ol>
              <button type="button" className="quiet" onClick={() => setSteps([...form.steps, emptyStep()])}>Add step</button>
            </fieldset>

            <fieldset>
              <legend>Nutrients (per serving, whole numbers)</legend>
              <div className="editor-grid">
                {(['calories', 'protein', 'carbohydrate', 'fat'] as const).map((k) => (
                  <label key={k}>{k === 'calories' ? 'Calories (kCal)' : `${k[0].toUpperCase()}${k.slice(1)} (g)`}
                    <input inputMode="numeric" value={form.nutrients[k]} onChange={(e) => set({ nutrients: { ...form.nutrients, [k]: e.target.value } })} />
                  </label>
                ))}
              </div>
            </fieldset>

            <label>Cover photo (JPEG, PNG or WebP, up to 10 MB)
              <input type="file" accept="image/jpeg,image/png,image/webp" onChange={(e) => { void choosePhoto(e.target.files?.[0]); e.target.value = '' }} />
            </label>
            {photo && <p className="run-note">{photo.name} will be uploaded when you save.</p>}
            {photoError && <p className="answer-error" role="alert">{photoError}</p>}

            <div className="kitchen-actions editor-actions">
              <button type="button" className="composer-send" disabled={busy} onClick={() => void run(null)}>{busy ? 'Working…' : 'Save draft'}</button>
              <button type="button" className="quiet" disabled={busy} onClick={() => setConfirm('private')}>Publish privately</button>
              <button type="button" className="quiet" disabled={busy} onClick={() => setConfirm('public')}>Submit for review</button>
            </div>
            {confirm && (
              <div className="kitchen-confirm" role="alertdialog" aria-label="Confirm">
                <p>
                  {confirm === 'private'
                    ? 'Save this recipe and publish it privately on your Lidl account?'
                    : 'Save this recipe and submit it to Lidl for public review?'} Are you sure?
                </p>
                <button type="button" className="composer-send" onClick={() => void run(confirm)}>Confirm</button>
                <button type="button" className="quiet" onClick={() => setConfirm(null)}>Cancel</button>
              </div>
            )}
          </div>
        )}
        {note && <p className="run-note" role="status">{note}</p>}
        <ErrorLine error={error} onLogin={onLogin} />
      </div>
    </aside>
  )
}
