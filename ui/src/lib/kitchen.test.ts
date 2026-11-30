import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  addDays, detailToForm, editToPayload, emptyForm, emptyIngredient, emptyStep, isoDate, photoProblem, parseClock, parseIsoDate, weekStart, weekLabel,
  type RecipeDetail, type RecipeForm,
  favoritesReducer, FAVORITES_START, formatStep, kitchenApi, KitchenError, parseKitchenHash, scaleAmount,
  type DeviceSetting, type FavoritesAction, type FavoritesState, shoppingAmount, sourcesNote, type ShoppingLine,
} from './kitchen'

const dev = (over: Partial<DeviceSetting>): { device: DeviceSetting } => ({
  device: { mode: null, temperature: null, speed: null, time_s: null, weight: null, reverse: false, turbo: false, ...over },
})

describe('formatStep extras', () => {
  it('writes eggs, cleaning and ramp settings', () => {
    expect(formatStep(dev({ mode: 'cooking_eggs', time_s: 1080, egg_size: 'large', egg_texture: 'waxy_soft' }))).toContain('jajka large waxy soft')
    expect(formatStep(dev({ mode: 'ramp', ramp: [{ speed: 4, time_s: 10 }, { speed: 5, time_s: 20 }] }))).toContain('rampa 4×0:10, 5×0:20')
    expect(formatStep(dev({ mode: 'precleaning', cleaning_duration: 'short' }))).toContain('czyszczenie short')
  })
})

describe('formatStep', () => {
  it('writes a cooking step', () => {
    expect(formatStep(dev({ mode: 'customized', temperature: 100, speed: 1, time_s: 600 }))).toBe('Gotowanie · 100 °C · obr. 1 · 10:00')
  })
  it('writes a scale step', () => {
    expect(formatStep(dev({ mode: 'scale', weight: 10 }))).toBe('Waga · 10 g')
  })
  it('writes a steaming step with seconds padded', () => {
    expect(formatStep(dev({ mode: 'steaming', time_s: 65 }))).toBe('Gotowanie na parze · 1:05')
  })
  it('is empty without a device', () => {
    expect(formatStep({ device: null })).toBe('')
  })
})

describe('scaleAmount', () => {
  it('scales numbers, comma decimals and fractions', () => {
    expect(scaleAmount('10', 1, 2)).toBe('20')
    expect(scaleAmount('0,5', 1, 2)).toBe('1')
    expect(scaleAmount('1 1/2', 1, 2)).toBe('3')
  })
  it('gives null for text and for no amount', () => {
    expect(scaleAmount('szczypta', 1, 2)).toBeNull()
    expect(scaleAmount('2-3', 1, 2)).toBeNull()
    expect(scaleAmount(null, 1, 2)).toBeNull()
  })
  it('keeps the amount when there is no base', () => {
    expect(scaleAmount('1/2', 0, 4)).toBe('0.5')
  })
})

describe('parseKitchenHash', () => {
  it('reads a recipe link', () => {
    expect(parseKitchenHash('#kitchen/recipe/42')).toEqual({ recipeId: 42 })
  })
  it('ignores other hashes', () => {
    expect(parseKitchenHash('')).toBeNull()
    expect(parseKitchenHash('#kitchen')).toBeNull()
    expect(parseKitchenHash('#kitchen/recipe/x')).toBeNull()
  })
})

describe('kitchenApi', () => {
  afterEach(() => vi.unstubAllGlobals())
  const stub = (status: number, body: unknown) => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status }))
    vi.stubGlobal('fetch', fetchMock)
    return fetchMock
  }

  it('builds repeated params for search', async () => {
    const f = stub(200, { total: 0, page: 1, total_pages: 0, recipes: [] })
    await kitchenApi.search({ q: 'leczo', category: ['1', '2'], duration_max: 30, page: 2 })
    expect(f.mock.calls[0][0]).toBe('/api/kitchen/v1/search?q=leczo&category=1&category=2&duration_max=30&page=2')
  })
  it('sends json on bodyless posts', async () => {
    const f = stub(200, { removed: 0 })
    await kitchenApi.clearChecked()
    expect(f.mock.calls[0][1]).toMatchObject({ method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}' })
  })
  it('clears the shopping list with a bodyless DELETE', async () => {
    const f = stub(200, { removed: 3 })
    expect(await kitchenApi.clearShopping()).toEqual({ removed: 3 })
    expect(f.mock.calls[0][0]).toBe('/api/kitchen/v1/shopping')
    expect(f.mock.calls[0][1]).toMatchObject({ method: 'DELETE' })
    expect(f.mock.calls[0][1].body).toBeUndefined()
  })
  it('clears a planner week by start and days', async () => {
    const f = stub(200, { removed: 2 })
    await kitchenApi.clearPlan('2026-11-23')
    expect(f.mock.calls[0][0]).toBe('/api/kitchen/v1/plan?start=2026-11-23&days=7')
    expect(f.mock.calls[0][1]).toMatchObject({ method: 'DELETE' })
    await kitchenApi.clearPlan('2026-11-23', 3)
    expect(f.mock.calls[1][0]).toBe('/api/kitchen/v1/plan?start=2026-11-23&days=3')
  })
  it('turns a network failure into a KitchenError', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('failed')))
    const error = await kitchenApi.session().catch((e) => e)
    expect(error).toBeInstanceOf(KitchenError)
    expect(error.message).toBe('NOVA did not answer.')
  })
  it('survives a null json body', async () => {
    stub(500, null)
    const error = await kitchenApi.session().catch((e) => e)
    expect(error).toMatchObject({ message: "NOVA's core answered 500.", status: 500 })
  })
  it('surfaces login_needed with the status and sentence', async () => {
    stub(403, { error: 'Not logged in.', kitchen: 'login_needed' })
    const error = await kitchenApi.favorites().catch((e) => e)
    expect(error).toBeInstanceOf(KitchenError)
    expect(error).toMatchObject({ message: 'Not logged in.', status: 403, loginNeeded: true })
  })
})

describe('favoritesReducer', () => {
  const run = (actions: FavoritesAction[], from: FavoritesState = FAVORITES_START) => actions.reduce(favoritesReducer, from)
  const ids = (s: FavoritesState) => (s.ids ? [...s.ids].sort((a, b) => a - b) : null)
  const loaded = (list: number[], seq = 1) => run([
    { type: 'loadStart', seq }, { type: 'pageLoaded', seq, ids: list }, { type: 'loadDone', seq },
  ])
  const boom = new Error('page 2 failed')

  it('keeps a toggle made during a load over the load result', () => {
    const s = run([
      { type: 'loadStart', seq: 1 },
      { type: 'pageLoaded', seq: 1, ids: [1, 2] },
      { type: 'toggled', id: 2, on: false },
      { type: 'toggled', id: 3, on: true },
      { type: 'loadDone', seq: 1 },
    ])
    expect(ids(s)).toEqual([1, 3])
    expect(s.loading).toBe(false)
    expect(s.pending.size).toBe(0)
  })
  it('shows a toggle at once, also during a load', () => {
    expect(ids(run([{ type: 'loadStart', seq: 1 }, { type: 'toggled', id: 5, on: true }]))).toEqual([5])
  })
  it('does not re-apply a toggle made after a load to a later load', () => {
    const s = run([
      { type: 'toggled', id: 2, on: false },
      { type: 'loadStart', seq: 2 }, { type: 'pageLoaded', seq: 2, ids: [1, 2] }, { type: 'loadDone', seq: 2 },
    ], loaded([1, 2]))
    expect(ids(s)).toEqual([1, 2])
  })
  it('replaces the set after a full load', () => {
    const s = run([{ type: 'loadStart', seq: 2 }, { type: 'pageLoaded', seq: 2, ids: [3] }, { type: 'loadDone', seq: 2 }], loaded([1, 2]))
    expect(ids(s)).toEqual([3])
    expect(s.partial).toBe(false)
    expect(s.error).toBeNull()
  })
  it('unions with the old set after a partial load and keeps the error', () => {
    const s = run([
      { type: 'loadStart', seq: 2 }, { type: 'pageLoaded', seq: 2, ids: [3] }, { type: 'loadFailed', seq: 2, error: boom },
    ], loaded([1, 2]))
    expect(ids(s)).toEqual([1, 2, 3])
    expect(s.partial).toBe(true)
    expect(s.error).toBe(boom)
    expect(s.loading).toBe(false)
  })
  it('applies toggles made during a failed load', () => {
    const s = run([
      { type: 'loadStart', seq: 2 }, { type: 'toggled', id: 1, on: false }, { type: 'loadFailed', seq: 2, error: boom },
    ], loaded([1, 2]))
    expect(ids(s)).toEqual([2])
  })
  it('clears the error when the next load starts', () => {
    const failed = run([{ type: 'loadStart', seq: 1 }, { type: 'loadFailed', seq: 1, error: boom }])
    expect(run([{ type: 'loadStart', seq: 2 }], failed).error).toBeNull()
  })
  it('ignores results of a load that was replaced', () => {
    const s = run([
      { type: 'loadStart', seq: 1 }, { type: 'loadStart', seq: 2 },
      { type: 'pageLoaded', seq: 1, ids: [9] }, { type: 'loadDone', seq: 1 },
    ])
    expect(s.loading).toBe(true)
    expect(ids(run([{ type: 'pageLoaded', seq: 2, ids: [1] }, { type: 'loadDone', seq: 2 }], s))).toEqual([1])
  })
  it('keeps toggles when a load replaces a running one', () => {
    const s = run([
      { type: 'loadStart', seq: 1 }, { type: 'toggled', id: 4, on: true }, { type: 'loadStart', seq: 2 }, { type: 'loadDone', seq: 2 },
    ])
    expect(ids(s)).toEqual([4])
  })
  it('clears everything on logout and drops a late load result', () => {
    const s = run([{ type: 'loadStart', seq: 2 }, { type: 'toggled', id: 7, on: true }, { type: 'loggedOut' }], loaded([1]))
    expect(s).toEqual(FAVORITES_START)
    expect(run([{ type: 'pageLoaded', seq: 2, ids: [1] }, { type: 'loadDone', seq: 2 }], s)).toEqual(FAVORITES_START)
  })
})

describe('editToPayload', () => {
  const base = () => ({ ...emptyForm(), name: ' Leczo ' })

  it('omits empty optional fields', () => {
    expect(editToPayload({ ...emptyForm(), name: 'Leczo', groupsDirty: false, stepsDirty: false })).toEqual({ name: 'Leczo' })
  })

  it('rounds nutrients to whole numbers and drops blank ones', () => {
    const form = { ...base(), nutrients: { calories: '250.6', protein: '12,4', carbohydrate: '', fat: '0' } }
    expect(editToPayload(form).nutrients).toEqual({ calories: 251, protein: 12, fat: 0 })
  })

  it('maps steps to EditStep with text and only the keys EditStep knows', () => {
    const form = {
      ...base(),
      steps: [
        { ...emptyStep(), title: 'Mix', text: 'Stir well', program: 'customized', temperature: '100', speed: '1', time: '10:00', reverse: true },
        { ...emptyStep(), text: 'Serve' },
        emptyStep(),
      ],
    }
    expect(editToPayload(form).steps).toEqual([
      { title: 'Mix', text: 'Stir well', program: 'customized', temperature_celsius: 100, speed: 1, time_seconds: 600, reverse: true },
      { text: 'Serve' },
    ])
  })

  it('sends ramp levels, egg size and cleaning duration for their programs', () => {
    const form = {
      ...base(),
      steps: [
        { ...emptyStep(), text: 'a', program: 'ramp', ramp: [{ speed: '4', time: '10' }, { speed: '5', time: '0:10' }, { speed: '', time: '' }] },
        { ...emptyStep(), text: 'b', program: 'cooking_eggs', egg_size: 'large', egg_texture: 'hard' },
        { ...emptyStep(), text: 'c', program: 'precleaning', cleaning_duration: 'short' },
      ],
    }
    expect(editToPayload(form).steps).toEqual([
      { text: 'a', program: 'ramp', ramp_steps: [{ speed: 4, time_seconds: 10 }, { speed: 5, time_seconds: 10 }] },
      { text: 'b', program: 'cooking_eggs', egg_size: 'large', egg_texture: 'hard' },
      { text: 'c', program: 'precleaning', cleaning_duration: 'short' },
    ])
  })

  it('keeps device fields of a step without a program out', () => {
    const form = { ...base(), steps: [{ ...emptyStep(), text: 'a', temperature: '90', time: '5:00' }] }
    expect(editToPayload(form).steps).toEqual([{ text: 'a' }])
  })

  it('links ingredient ids, drops blank ingredients and empty groups', () => {
    const form = {
      ...base(),
      groups: [
        { name: '', ingredients: [{ ...emptyIngredient(), name: 'Papryka', amount: '2', unit: 'szt.', ingredient_id: 7 }, emptyIngredient()] },
        { name: 'Sos', ingredients: [{ ...emptyIngredient(), name: 'Sól', optional: true }] },
        { name: 'Pusta', ingredients: [emptyIngredient()] },
      ],
    }
    expect(editToPayload(form).ingredient_groups).toEqual([
      { ingredients: [{ name: 'Papryka', amount: '2', unit: 'szt.', ingredient_id: 7 }] },
      { name: 'Sos', ingredients: [{ name: 'Sól', optional: true }] },
    ])
  })

  it('leaves groups and steps out when they were not changed', () => {
    const payload = editToPayload({ ...base(), groupsDirty: false, stepsDirty: false })
    expect(Object.keys(payload)).toEqual(['name'])
  })

  it('sends numbers, picks and trimmed text and nothing else', () => {
    const form = {
      ...emptyForm(), name: 'A', description: ' d ', tips: 't', complexity: 3, category_ids: [1, 2],
      duration_min: '45', prep_min: '10.4', servings: '4', serving_unit: 'porcje', groupsDirty: false, stepsDirty: false,
    }
    expect(editToPayload(form)).toEqual({
      name: 'A', description: 'd', tips: 't', complexity: 3, category_ids: [1, 2], duration_min: 45, prep_min: 10,
      servings: 4, serving_unit: 'porcje',
    })
  })
})

describe('editToPayload against the loaded form', () => {
  const loaded = (): RecipeForm => ({
    ...emptyForm(), name: 'Leczo', description: 'd', tips: 't', complexity: 3, category_ids: [9, 55],
    duration_min: '30', prep_min: '10', servings: '4', serving_unit: 'porcje',
    nutrients: { calories: '250', protein: '12', carbohydrate: '', fat: '' },
    groups: [{ name: '', ingredients: [{ ...emptyIngredient(), name: 'Papryka', optional: true }] }],
    steps: [
      { ...emptyStep(), keep: 0, text: 'Jajka', title: 'A', program: 'cooking_eggs', egg_size: 'large' },
      { ...emptyStep(), keep: 1, text: 'Rampa', program: 'ramp' },
    ],
    groupsDirty: false, stepsDirty: false,
  })

  it('gives an empty payload for an unchanged form', () => {
    const initial = loaded()
    expect(editToPayload(structuredClone(initial), initial)).toEqual({})
  })

  it('sends only the changed name', () => {
    const initial = loaded()
    expect(editToPayload({ ...structuredClone(initial), name: 'Inne' }, initial)).toEqual({ name: 'Inne' })
  })

  it('sends only the nutrient that was edited, and clears description with an empty string', () => {
    const initial = loaded()
    const form = { ...structuredClone(initial), description: '', nutrients: { ...initial.nutrients, fat: '4.6' } }
    expect(editToPayload(form, initial)).toEqual({ description: '', nutrients: { fat: 5 } })
  })

  it('sends categories when they differ, an empty list included', () => {
    const initial = loaded()
    expect(editToPayload({ ...structuredClone(initial), category_ids: [55, 9] }, initial)).toEqual({})
    expect(editToPayload({ ...structuredClone(initial), category_ids: [9] }, initial)).toEqual({ category_ids: [9] })
    expect(editToPayload({ ...structuredClone(initial), category_ids: [] }, initial)).toEqual({ category_ids: [] })
  })

  it('sends kept steps as keep, text and a non-empty title only, in the form order', () => {
    const initial = loaded()
    const form = { ...structuredClone(initial), stepsDirty: true, steps: [...initial.steps].reverse() }
    expect(editToPayload(form, initial).steps).toEqual([{ keep: 1, text: 'Rampa' }, { keep: 0, title: 'A', text: 'Jajka' }])
  })

  it('keeps the optional flag of an ingredient that was edited', () => {
    const initial = loaded()
    const form = structuredClone(initial)
    form.groups[0].ingredients[0].amount = '3'
    form.groupsDirty = true
    expect(editToPayload(form, initial).ingredient_groups).toEqual([{ ingredients: [{ name: 'Papryka', amount: '3', optional: true }] }])
  })
})

describe('parseClock', () => {
  it('reads m:ss and plain seconds', () => {
    expect(parseClock('10:00')).toBe(600)
    expect(parseClock('1:05')).toBe(65)
    expect(parseClock(' 90 ')).toBe(90)
  })
  it('rejects text and bad seconds', () => {
    expect(parseClock('')).toBeNull()
    expect(parseClock('1:75')).toBeNull()
    expect(parseClock('abc')).toBeNull()
  })
})

describe('detailToForm', () => {
  it('reads a recipe into a form that is not dirty', () => {
    const recipe = {
      name: 'Leczo', description: 'd', tips: '', complexity: 'Łatwy', categories: ['Zupy', 'Dawna'], category_ids: [9, 55], duration_min: 30, prep_min: null,
      default_serving_id: 5, nutrients: [{ name: 'calories', unit: 'kCal', amount: 250 }],
      servings: [{
        id: 5, amount: 4, unit: 'porcje',
        ingredient_groups: [{ name: null, ingredients: [{ name: 'Papryka', amount: '2', unit: 'szt.', ingredient_id: 7, description: null, optional: true }] }],
        steps: [{ order: 0, title: null, text: 'Gotuj', device: { mode: 'customized', temperature: 100, speed: 1, time_s: 600, weight: null, reverse: false, turbo: false } }],
      }],
    } as unknown as RecipeDetail
    const options = { complexity_levels: [{ id: 3, name: 'Łatwy', level: 1 }], categories: [{ id: 9, name: 'Zupy' }] } as never
    const form = detailToForm(recipe, options)
    expect(form).toMatchObject({
      complexity: 3, category_ids: [9, 55], duration_min: '30', prep_min: '', servings: '4', serving_unit: 'porcje',
      groupsDirty: false, stepsDirty: false, nutrients: { calories: '250' },
    })
    expect(form.steps[0]).toMatchObject({ program: 'customized', temperature: '100', speed: '1', time: '10:00' })
    expect(form.groups[0].ingredients[0].ingredient_id).toBe(7)
    expect(form.groups[0].ingredients[0].optional).toBe(true)
    expect(form.steps[0]).toMatchObject({ keep: 0 })
  })
})

describe('weekStart', () => {
  const day = (iso: string) => isoDate(weekStart(parseIsoDate(iso)))

  it('is the Monday of the week, Sunday included', () => {
    expect(day('2026-11-24')).toBe('2026-11-23') // Tuesday
    expect(day('2026-11-23')).toBe('2026-11-23') // Monday
    expect(day('2026-11-29')).toBe('2026-11-23') // Sunday
  })

  it('crosses a year boundary', () => {
    expect(day('2027-01-01')).toBe('2026-12-28')
    expect(isoDate(addDays(parseIsoDate('2026-12-28'), 7))).toBe('2027-01-04')
    expect(isoDate(addDays(parseIsoDate('2027-01-04'), -7))).toBe('2026-12-28')
  })

  it('is not moved by a daylight-saving change', () => {
    vi.stubEnv('TZ', 'Europe/Warsaw') // clocks go forward on 2026-03-29 and back on 2026-10-25
    try {
      expect(new Date(2026, 2, 29, 12).getTimezoneOffset()).toBe(-120) // the zone really is Warsaw
      expect(day('2026-03-29')).toBe('2026-03-23')
      expect(day('2026-03-30')).toBe('2026-03-30')
      expect(isoDate(addDays(parseIsoDate('2026-03-23'), 7))).toBe('2026-03-30')
      expect(isoDate(addDays(parseIsoDate('2026-03-30'), -7))).toBe('2026-03-23')
      expect(isoDate(addDays(parseIsoDate('2026-10-19'), 7))).toBe('2026-10-26')
      expect(day('2026-10-25')).toBe('2026-10-19')
      expect(isoDate(parseIsoDate('2026-03-29'))).toBe('2026-03-29')
    } finally {
      vi.unstubAllEnvs()
    }
  })
})

describe('photoProblem', () => {
  it('accepts jpeg, png and webp up to 10 MB', () => {
    for (const type of ['image/jpeg', 'image/png', 'image/webp']) expect(photoProblem({ type, size: 10 * 1024 * 1024 })).toBeNull()
  })
  it('rejects other types and bigger files with a clear message', () => {
    expect(photoProblem({ type: 'image/gif', size: 10 })).toMatch(/JPEG, PNG or WebP/)
    expect(photoProblem({ type: 'image/png', size: 10 * 1024 * 1024 + 1 })).toMatch(/larger than 10 MB/)
  })
})

describe('weekLabel', () => {
  it('names a week inside one month', () => expect(weekLabel(parseIsoDate('2026-11-23'))).toBe('23–29 Nov'))
  it('crosses a month', () => expect(weekLabel(parseIsoDate('2026-11-30'))).toBe('30 Nov – 6 Dec'))
  it('crosses a year', () => expect(weekLabel(parseIsoDate('2026-12-28'))).toBe('28 Dec 2026 – 3 Jan 2027'))
})

describe('shopping line text', () => {
  const line = (over: Partial<ShoppingLine>): ShoppingLine => ({
    id: 1, item: 'olej', amount: 6.67, unit: 'g', sources: [1], checked: false,
    parts: [{ amount: 6.67, unit: 'g' }], display: '6,67 g', ...over,
  })
  it('shows the server display, or the old amount and unit when a line has none', () => {
    expect(shoppingAmount(line({ display: '6,67 g + 2 łyżka' }))).toBe('6,67 g + 2 łyżka')
    expect(shoppingAmount(line({ display: undefined as unknown as string, amount: 2.5, unit: 'l' }))).toBe('2.5 l')
    expect(shoppingAmount(line({ display: '' }))).toBe('')
  })
  it('counts recipes only when more than one fed the line', () => {
    expect(sourcesNote(line({ sources: [1] }))).toBe('')
    expect(sourcesNote(line({ sources: [] }))).toBe('')
    expect(sourcesNote(line({ sources: [1, 2] }))).toBe('· 2 recipes')
  })
})
