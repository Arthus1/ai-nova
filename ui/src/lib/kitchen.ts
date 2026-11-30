// Kitchen: Monsieur Cuisine recipes, the planner and the shopping list, served by the core under /api/kitchen/v1.

export type RecipeCard = {
  id: number; translation_id: number | null; name: string; image: string | null
  duration_min: number | null; prep_min: number | null
  complexity: string | null; complexity_level: number | null
  rating: number | null; rating_count: number
  device_types: string[]; categories: string[]
  url: string | null; status: string | null; markdown: string
}
export type SearchPage = { total: number; page: number; total_pages: number; recipes: RecipeCard[] }
export type Ingredient = {
  name: string; amount: string | null; unit: string | null; ingredient_id: number | null; description: string | null
  optional?: boolean
}
export type IngredientGroup = { name: string | null; ingredients: Ingredient[] }
export type DeviceSetting = {
  mode: string | null; temperature: number | null; speed: number | null; time_s: number | null
  weight: number | null; reverse: boolean; turbo: boolean
  egg_size?: string | null; egg_texture?: string | null; cleaning_duration?: string | null
  ramp?: { speed: number | null; time_s: number | null }[] | null
}
export type Step = { order: number; title: string | null; text: string; device: DeviceSetting | null }
export type Serving = { id: number; amount: number; unit: string; ingredient_groups: IngredientGroup[]; steps: Step[] }
export type Nutrient = { name: string; unit: string; amount: number }
export type RecipeDetail = RecipeCard & {
  description: string; tips: string; default_serving_id: number | null
  servings: Serving[]; nutrients: Nutrient[]; own: boolean
  /** own recipes only: the ids behind `categories` */
  category_ids?: number[]
}
export type Review = { id: number; rating: number; text: string; author: string; date: string }
export type ReviewPage = { total: number; page: number; total_pages: number; reviews: Review[] }

export type FilterOption = { identifier: string; name: string }
export type Filter = { identifier: string; type: string; name: string; options: FilterOption[] }

export type SessionState = 'never' | 'logged_in' | 'expired' | 'unknown'
export type SessionStatus = {
  state: SessionState; checked_at: number | null; login_running: boolean; user?: { name: string }
}

export type PlanSlot = 'breakfast' | 'lunch' | 'dinner' | 'snack'
export type PlanEntry = {
  id: number; day: string; slot: PlanSlot; recipe_id: number; name: string; image: string | null; servings: number
}
export type PlanWeek = { start: string; days: number; entries: PlanEntry[] }
export type ShoppingPart = { amount: number | null; unit: string }
export type ShoppingLine = {
  id: number; item: string; amount: number | null; unit: string; sources: number[]; checked: boolean
  /** one entry per unit, e.g. grams and spoons of the same oil */
  parts: ShoppingPart[]
  /** the parts as the server writes them, e.g. "2 łyżka + 30 g" */
  display: string
}

/** What to buy of a line: the server's display, or the plain amount and unit for an older server. */
export function shoppingAmount(l: ShoppingLine): string {
  if (typeof l.display === 'string') return l.display
  return [l.amount === null ? null : String(Math.round(l.amount * 100) / 100), l.unit].filter(Boolean).join(' ')
}

/** "· 2 recipes" when more than one recipe fed the line, otherwise nothing. */
export function sourcesNote(l: Pick<ShoppingLine, 'sources'>): string {
  return l.sources.length > 1 ? `· ${l.sources.length} recipes` : ''
}

export type RecipeEdit = {
  name?: string; description?: string; tips?: string; complexity?: number; category_ids?: number[]
  duration_min?: number; prep_min?: number; servings?: number; serving_unit?: string
  ingredient_groups?: { name?: string | null; ingredients: { name: string; amount?: string | number | null; unit?: string | null; ingredient_id?: number | null; optional?: boolean }[] }[]
  steps?: {
    title?: string | null; text?: string; program?: string | null; temperature_celsius?: number | null
    speed?: number | null; time_seconds?: number | null; weight_grams?: number | null; reverse?: boolean | null
    egg_size?: 'small' | 'medium' | 'large' | null; egg_texture?: string | null; cleaning_duration?: string | null
    ramp_steps?: { speed: number; time_seconds: number }[] | null
    /** the index of a current step to carry over as it is; only title and text may come with it */
    keep?: number
  }[]
  nutrients?: { calories?: number | null; protein?: number | null; carbohydrate?: number | null; fat?: number | null }
}
export type CreationOptions = {
  complexity_levels: { id: number; name: string; level: number }[]
  categories: { id: number; name: string }[]
  serving_units: string[]
  ingredient_units: { name: string; short_name: string | null }[]
  device_types: { id: number; name: string; slug: string }[]
  programs: ProgramSpec[]
}
/** A device program the editor offers: the step fields it takes and, for eggs and pre-cleaning, the allowed values. */
export type ProgramSpec = {
  id: string; label: string; fields: string[]
  options?: { egg_sizes?: string[]; egg_textures?: string[]; cleaning_durations?: string[] }
}
export type IngredientHit = { id: number | null; name: string; unit: string | null }

export type SearchQuery = {
  q?: string; category?: string[]; ingredient_category?: string[]; complexity?: string
  duration_max?: number; rating_min?: number; sort?: string; page?: number
}

/** An API error: the API's own sentence, its status, and whether a login would fix it. */
export class KitchenError extends Error {
  status: number
  loginNeeded: boolean
  constructor(message: string, status: number, loginNeeded = false) {
    super(message)
    this.name = 'KitchenError'
    this.status = status
    this.loginNeeded = loginNeeded
  }
}

async function call<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  let response: Response
  try {
    response = await fetch(path, {
      method,
      headers: body === undefined ? undefined : { 'content-type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new KitchenError('NOVA did not answer.', 0)
  }
  const data = (await response.json().catch(() => null)) ?? {}
  if (!response.ok) {
    const message = typeof data.error === 'string' ? data.error : `NOVA's core answered ${response.status}.`
    throw new KitchenError(message, response.status, data.kitchen === 'login_needed')
  }
  return data as T
}

const BASE = '/api/kitchen/v1'

/** Repeated keys for lists (`category=a&category=b`), nothing for empty values. */
export function searchQuery(query: SearchQuery | Record<string, string | number | string[] | undefined>): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === '') continue
    if (Array.isArray(value)) value.forEach((v) => params.append(key, v))
    else params.append(key, String(value))
  }
  return params.toString()
}

export const kitchenApi = {
  filters: () => call<Filter[]>(`${BASE}/filters`),
  search: (query: SearchQuery) => call<SearchPage>(`${BASE}/search?${searchQuery(query)}`),
  recipe: (id: number) => call<RecipeDetail>(`${BASE}/recipes/${id}`),
  reviews: (id: number, page = 1, size = 10) => call<ReviewPage>(`${BASE}/recipes/${id}/reviews?page=${page}&size=${size}`),
  session: () => call<SessionStatus>(`${BASE}/session`),
  login: () => call<{ started: boolean }>(`${BASE}/session/login`, 'POST', {}),
  favorites: (page = 1, size = 20) => call<SearchPage>(`${BASE}/favorites?page=${page}&size=${size}`),
  addFavorite: (translationId: number) =>
    call<{ translation_id: number; favorite: boolean }>(`${BASE}/favorites`, 'POST', { translation_id: translationId }),
  removeFavorite: (translationId: number) =>
    call<{ translation_id: number; favorite: boolean }>(`${BASE}/favorites/${translationId}`, 'DELETE'),

  myRecipes: (statuses: string[] = [], page = 1) =>
    call<SearchPage>(`${BASE}/my-recipes?${searchQuery({ status: statuses, page })}`),
  myRecipe: (id: number) => call<RecipeDetail>(`${BASE}/my-recipes/${id}`),
  editRecipe: (id: number, edit: RecipeEdit) => call<RecipeDetail>(`${BASE}/my-recipes/${id}`, 'PUT', edit),
  createRecipe: (edit: RecipeEdit) => call<RecipeDetail>(`${BASE}/my-recipes`, 'POST', edit),
  creationOptions: () => call<CreationOptions>(`${BASE}/authoring/options`),
  ingredients: (q: string, limit = 10) =>
    call<IngredientHit[]>(`${BASE}/authoring/ingredients?${searchQuery({ q, limit })}`),
  uploadPhoto: (id: number, dataBase64: string, mime: string) =>
    call<object>(`${BASE}/my-recipes/${id}/photo`, 'POST', { data_base64: dataBase64, mime }),
  publish: (id: number, isPublic: boolean) => call<object>(`${BASE}/my-recipes/${id}/publish`, 'POST', { public: isPublic }),
  deleteRecipe: (id: number) => call<object>(`${BASE}/my-recipes/${id}/delete`, 'POST', {}),
  restoreRecipe: (id: number) => call<object>(`${BASE}/my-recipes/${id}/restore`, 'POST', {}),

  plan: (start?: string, days = 7) => call<PlanWeek>(`${BASE}/plan?${searchQuery({ start, days })}`),
  addToPlan: (day: string, slot: PlanSlot, recipeId: number, servings = 2) =>
    call<PlanEntry>(`${BASE}/plan`, 'POST', { day, slot, recipe_id: recipeId, servings }),
  clearPlan: (start: string, days = 7) =>
    call<{ removed: number }>(`${BASE}/plan?${searchQuery({ start, days })}`, 'DELETE'),
  removeFromPlan: (id: number) => call<{ id: number; removed: boolean }>(`${BASE}/plan/${id}`, 'DELETE'),

  shopping: () => call<{ items: ShoppingLine[] }>(`${BASE}/shopping`),
  addItem: (item: string, amount: number | null = null, unit = '') =>
    call<ShoppingLine>(`${BASE}/shopping`, 'POST', { item, amount, unit }),
  addRecipeToShopping: (recipeId: number, servings: number, servingId: number | null = null) =>
    call<{ items: ShoppingLine[] }>(`${BASE}/shopping/from-recipe`, 'POST', {
      recipe_id: recipeId, serving_id: servingId, servings,
    }),
  clearShopping: () => call<{ removed: number }>(`${BASE}/shopping`, 'DELETE'),
  clearChecked: () => call<{ removed: number }>(`${BASE}/shopping/clear-checked`, 'POST', {}),
  checkItem: (id: number, checked: boolean) => call<ShoppingLine>(`${BASE}/shopping/${id}`, 'PUT', { checked }),
  removeItem: (id: number) => call<{ id: number; removed: boolean }>(`${BASE}/shopping/${id}`, 'DELETE'),
}

const PROGRAM_NAMES: Record<string, string> = {
  customized: 'Gotowanie', steaming: 'Gotowanie na parze', roasting: 'Podsmażanie', scale: 'Waga',
  kneading: 'Ugniatanie', kneading_solid_dough: 'Ugniatanie', kneading_soft_dough: 'Ugniatanie',
  kneading_liquid_dough: 'Ugniatanie', sous_vide: 'Sous-vide', slow_cooking: 'Wolne gotowanie',
  fermentation: 'Fermentacja', rice_cooking: 'Gotowanie ryżu',
}

function clock(seconds: number): string {
  const m = Math.floor(seconds / 60)
  const s = seconds % 60
  return `${m}:${String(s).padStart(2, '0')}`
}

/** "Gotowanie · 100 °C · obr. 1 · 10:00": the device settings of a step on one line ('' when it has none). */
export function formatStep(step: Pick<Step, 'device'>): string {
  const d = step.device
  if (!d) return ''
  const parts: string[] = []
  if (d.mode) parts.push(PROGRAM_NAMES[d.mode] ?? d.mode.replace(/_/g, ' '))
  if (d.temperature) parts.push(`${d.temperature} °C`)
  if (d.speed) parts.push(`obr. ${d.speed}`)
  if (d.weight) parts.push(`${d.weight} g`)
  if (d.time_s) parts.push(clock(d.time_s))
  if (d.reverse) parts.push('wsteczne')
  if (d.turbo) parts.push('turbo')
  if (d.egg_size) parts.push(`jajka ${d.egg_size}${d.egg_texture ? ` ${d.egg_texture.replace(/_/g, ' ')}` : ''}`)
  if (d.cleaning_duration) parts.push(`czyszczenie ${d.cleaning_duration}`)
  if (d.ramp?.length) parts.push(`rampa ${d.ramp.map((l) => `${l.speed ?? '?'}×${clock(l.time_s ?? 0)}`).join(', ')}`)
  return parts.join(' · ')
}

function parseAmount(text: string): number | null {
  const s = text.trim().replace(',', '.')
  if (/^\d+(\.\d+)?$/.test(s)) return Number(s)
  const m = /^(?:(\d+)\s+)?(\d+)\/(\d+)$/.exec(s)
  if (m && Number(m[3])) return Number(m[1] ?? 0) + Number(m[2]) / Number(m[3])
  return null
}

/** An amount for another number of servings: a number, comma decimal, fraction or mixed one; text gives null. */
export function scaleAmount(amount: string | null, from: number, to: number): string | null {
  if (amount === null) return null
  const value = parseAmount(amount)
  if (value === null) return null
  const factor = from > 0 && to >= 0 ? to / from : 1
  return String(Math.round(value * factor * 100) / 100)
}

/** `#kitchen/recipe/42` opens recipe 42 in the Kitchen room. */
export function parseKitchenHash(hash: string): { recipeId: number } | null {
  const m = /^#kitchen\/recipe\/(\d+)$/.exec(hash)
  return m ? { recipeId: Number(m[1]) } : null
}

/**
 * The translation ids of the user's favorites, loaded page by page. `ids` is null until a load ends; `seq` names the
 * running load (null when idle) so results of a replaced load are dropped. `pending` holds only toggles made while a
 * load runs: that load may have fetched its pages before the toggle, so they win over its result.
 */
export type FavoritesState = {
  ids: Set<number> | null; loading: boolean; partial: boolean; error: Error | null
  seq: number | null; collected: Set<number>; pending: Map<number, boolean>
}
export type FavoritesAction =
  | { type: 'loadStart'; seq: number }
  | { type: 'pageLoaded'; seq: number; ids: number[] }
  | { type: 'loadFailed'; seq: number; error: Error }
  | { type: 'loadDone'; seq: number }
  | { type: 'toggled'; id: number; on: boolean }
  | { type: 'loggedOut' }

export const FAVORITES_START: FavoritesState = {
  ids: null, loading: false, partial: false, error: null, seq: null, collected: new Set(), pending: new Map(),
}

function withToggles(ids: Set<number>, pending: Map<number, boolean>): Set<number> {
  const next = new Set(ids)
  pending.forEach((on, id) => (on ? next.add(id) : next.delete(id)))
  return next
}

/** A full load replaces the set; a failed (partial) one adds what it found to the old set. */
export function favoritesReducer(state: FavoritesState, action: FavoritesAction): FavoritesState {
  switch (action.type) {
    case 'loadStart':
      return {
        ...state, loading: true, error: null, seq: action.seq, collected: new Set(),
        pending: state.loading ? state.pending : new Map(),
      }
    case 'toggled': {
      const pending = state.loading ? new Map(state.pending).set(action.id, action.on) : state.pending
      return { ...state, ids: withToggles(state.ids ?? new Set(), new Map([[action.id, action.on]])), pending }
    }
    case 'loggedOut':
      return FAVORITES_START
  }
  if (action.seq !== state.seq) return state
  switch (action.type) {
    case 'pageLoaded':
      return { ...state, collected: new Set([...state.collected, ...action.ids]) }
    case 'loadDone':
      return { ...FAVORITES_START, ids: withToggles(state.collected, state.pending) }
    case 'loadFailed':
      return {
        ...FAVORITES_START, partial: true, error: action.error,
        ids: withToggles(new Set([...(state.ids ?? []), ...state.collected]), state.pending),
      }
  }
}

// ---- the recipe editor's form and its payload ----

export type FormIngredient = { name: string; amount: string; unit: string; ingredient_id: number | null; optional: boolean }
export type FormGroup = { name: string; ingredients: FormIngredient[] }
export type FormStep = {
  title: string; text: string; program: string; temperature: string; speed: string; time: string; weight: string
  reverse: boolean; egg_size: string; egg_texture: string; cleaning_duration: string
  ramp: { speed: string; time: string }[]
  /** the index of the recipe's current step this one is; null for a new or rebuilt step */
  keep: number | null
  /** the current step's device settings, shown read-only while `keep` is set */
  device: DeviceSetting | null
}
/** The editor's state: every field is text as typed. `groupsDirty` / `stepsDirty` say whether the user changed them. */
export type RecipeForm = {
  name: string; description: string; tips: string; complexity: number | null; category_ids: number[]
  duration_min: string; prep_min: string; servings: string; serving_unit: string
  groups: FormGroup[]; steps: FormStep[]
  nutrients: { calories: string; protein: string; carbohydrate: string; fat: string }
  groupsDirty: boolean; stepsDirty: boolean
}

export const emptyStep = (): FormStep => ({
  title: '', text: '', program: '', temperature: '', speed: '', time: '', weight: '', reverse: false,
  egg_size: '', egg_texture: '', cleaning_duration: '', ramp: [], keep: null, device: null,
})
export const emptyIngredient = (): FormIngredient => ({ name: '', amount: '', unit: '', ingredient_id: null, optional: false })
export const emptyForm = (): RecipeForm => ({
  name: '', description: '', tips: '', complexity: null, category_ids: [], duration_min: '', prep_min: '',
  servings: '', serving_unit: '', groups: [{ name: '', ingredients: [emptyIngredient()] }], steps: [emptyStep()],
  nutrients: { calories: '', protein: '', carbohydrate: '', fat: '' }, groupsDirty: true, stepsDirty: true,
})

/** "10:00", "1:05" or plain seconds ("90") as seconds; null for anything else. */
export function parseClock(text: string): number | null {
  const s = text.trim()
  const m = /^(\d+):([0-5]?\d)$/.exec(s)
  if (m) return Number(m[1]) * 60 + Number(m[2])
  return /^\d+$/.test(s) ? Number(s) : null
}

const num = (text: string): number | undefined => {
  const s = text.trim().replace(',', '.')
  if (s === '') return undefined
  const n = Number(s)
  return Number.isFinite(n) ? n : undefined
}
const whole = (text: string): number | undefined => {
  const n = num(text)
  return n === undefined ? undefined : Math.round(n)
}
const filled = (text: string): string | undefined => (text.trim() === '' ? undefined : text.trim())

function stepPayload(step: FormStep): NonNullable<RecipeEdit['steps']>[number] {
  if (step.keep !== null) {
    const kept: NonNullable<RecipeEdit['steps']>[number] = { keep: step.keep, text: step.text.trim() }
    if (filled(step.title)) kept.title = step.title.trim()
    return kept
  }
  const out: NonNullable<RecipeEdit['steps']>[number] = { text: step.text.trim() }
  if (filled(step.title)) out.title = step.title.trim()
  if (!step.program) return out
  out.program = step.program
  const put = <K extends keyof typeof out>(key: K, value: (typeof out)[K] | undefined) => { if (value !== undefined) out[key] = value }
  put('temperature_celsius', num(step.temperature))
  put('speed', num(step.speed))
  const time = parseClock(step.time)
  put('time_seconds', time === null ? undefined : time)
  put('weight_grams', num(step.weight))
  if (step.reverse) out.reverse = true
  if (step.egg_size) out.egg_size = step.egg_size as 'small' | 'medium' | 'large'
  put('egg_texture', filled(step.egg_texture))
  put('cleaning_duration', filled(step.cleaning_duration))
  if (step.program === 'ramp') {
    out.ramp_steps = step.ramp.flatMap((r) => {
      const speed = num(r.speed)
      const seconds = parseClock(r.time)
      return speed === undefined || seconds === null ? [] : [{ speed, time_seconds: seconds }]
    })
  }
  return out
}

const sameIds = (a: number[], b: number[]) => a.length === b.length && [...a].sort().every((x, i) => x === [...b].sort()[i])

/**
 * The body for the create / edit routes. The API rejects unknown keys (422), so only RecipeEdit's own keys appear and
 * empty optional fields are left out. With `initial` (the form as loaded) a field is sent only when it differs, so an
 * unchanged form gives `{}` and rounded nutrients are never written back unless edited. Groups and steps are sent only
 * when changed; a kept step goes as `{keep, title?, text}` so the API carries its program over untouched.
 */
export function editToPayload(form: RecipeForm, initial: RecipeForm | null = null): RecipeEdit {
  const out: RecipeEdit = {}
  const differs = <K extends keyof RecipeForm>(key: K) => initial === null || form[key] !== initial[key]
  if (differs('name') && filled(form.name)) out.name = form.name.trim()
  for (const key of ['description', 'tips'] as const) {
    if (!differs(key)) continue
    if (filled(form[key])) out[key] = form[key].trim()
    else if (initial !== null) out[key] = '' // cleared by the user
  }
  if (differs('complexity') && form.complexity !== null) out.complexity = form.complexity
  if (initial === null ? form.category_ids.length > 0 : !sameIds(form.category_ids, initial.category_ids)) {
    out.category_ids = form.category_ids
  }
  for (const key of ['duration_min', 'prep_min'] as const) {
    const n = whole(form[key])
    if (differs(key) && n !== undefined) out[key] = n
  }
  const servings = num(form.servings)
  if (differs('servings') && servings !== undefined) out.servings = servings
  if (differs('serving_unit') && filled(form.serving_unit)) out.serving_unit = form.serving_unit.trim()
  if (form.groupsDirty) {
    out.ingredient_groups = form.groups.flatMap((g) => {
      const ingredients = g.ingredients.filter((i) => i.name.trim()).map((i) => {
        const item: { name: string; amount?: string; unit?: string; ingredient_id?: number; optional?: boolean } = { name: i.name.trim() }
        if (filled(i.amount)) item.amount = i.amount.trim()
        if (filled(i.unit)) item.unit = i.unit.trim()
        if (i.ingredient_id !== null) item.ingredient_id = i.ingredient_id
        if (i.optional) item.optional = true
        return item
      })
      if (!ingredients.length) return []
      return [filled(g.name) ? { name: g.name.trim(), ingredients } : { ingredients }]
    })
  }
  if (form.stepsDirty) {
    out.steps = form.steps.filter((s) => s.keep !== null || s.text.trim() || s.title.trim() || s.program).map(stepPayload)
  }
  const nutrients: NonNullable<RecipeEdit['nutrients']> = {}
  for (const key of ['calories', 'protein', 'carbohydrate', 'fat'] as const) {
    const n = whole(form.nutrients[key])
    if (n !== undefined && (initial === null || form.nutrients[key] !== initial.nutrients[key])) nutrients[key] = n
  }
  if (Object.keys(nutrients).length) out.nutrients = nutrients
  return out
}

/** One of my recipes as an editor form (groups and steps untouched until the user changes them). */
export function detailToForm(recipe: RecipeDetail, options: CreationOptions | null): RecipeForm {
  const serving = recipe.servings.find((s) => s.id === recipe.default_serving_id) ?? recipe.servings[0] ?? null
  const nutrient = (name: string) => {
    const n = recipe.nutrients.find((x) => x.name === name)
    return n ? String(Math.round(n.amount)) : ''
  }
  const text = (n: number | null) => (n ? String(n) : '')
  return {
    name: recipe.name, description: recipe.description, tips: recipe.tips,
    complexity: options?.complexity_levels.find((c) => c.name === recipe.complexity)?.id ?? null,
    category_ids: recipe.category_ids ?? [],
    duration_min: text(recipe.duration_min), prep_min: text(recipe.prep_min),
    servings: serving ? String(serving.amount) : '', serving_unit: serving?.unit ?? '',
    groups: serving?.ingredient_groups.map((g) => ({
      name: g.name ?? '',
      ingredients: g.ingredients.map((i) => ({
        name: i.name, amount: i.amount ?? '', unit: i.unit ?? '', ingredient_id: i.ingredient_id, optional: i.optional ?? false,
      })),
    })) ?? [],
    steps: serving?.steps.map((s, i) => ({
      ...emptyStep(), keep: i, device: s.device, title: s.title ?? '', text: s.text, program: s.device?.mode ?? '',
      egg_size: s.device?.egg_size ?? '', egg_texture: s.device?.egg_texture ?? '',
      cleaning_duration: s.device?.cleaning_duration ?? '',
      ramp: (s.device?.ramp ?? []).map((l) => ({ speed: String(l.speed ?? ''), time: l.time_s ? clock(l.time_s) : '' })),
      temperature: text(s.device?.temperature ?? null), speed: text(s.device?.speed ?? null),
      weight: text(s.device?.weight ?? null), reverse: s.device?.reverse ?? false,
      time: s.device?.time_s ? clock(s.device.time_s) : '',
    })) ?? [],
    nutrients: { calories: nutrient('calories'), protein: nutrient('protein'), carbohydrate: nutrient('carbohydrate'), fat: nutrient('fat') },
    groupsDirty: false, stepsDirty: false,
  }
}

// ---- local dates for the planner (no UTC shift: "2026-11-24" is the viewer's own 24th) ----

export function isoDate(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}
/** "2026-11-24" as local noon, which no daylight-saving change can move to another day. */
export function parseIsoDate(text: string): Date {
  const [y, m, d] = text.split('-').map(Number)
  return new Date(y, m - 1, d, 12)
}
/** `days` calendar days later (or earlier), by the calendar and not by 24-hour steps. */
export function addDays(d: Date, days: number): Date {
  const next = new Date(d.getFullYear(), d.getMonth(), d.getDate() + days, 12)
  return next
}
/** The Monday of d's week, as local noon. */
export function weekStart(d: Date): Date {
  const back = (d.getDay() + 6) % 7
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() - back, 12)
}

const WEEK_MONTH = new Intl.DateTimeFormat('en-GB', { month: 'short' })
/** "23–29 Nov", "30 Nov – 6 Dec" or "29 Dec 2026 – 4 Jan 2027" for the seven days from `start`. */
export function weekLabel(start: Date): string {
  const end = addDays(start, 6)
  const m = (d: Date) => WEEK_MONTH.format(d)
  if (start.getFullYear() !== end.getFullYear())
    return `${start.getDate()} ${m(start)} ${start.getFullYear()} – ${end.getDate()} ${m(end)} ${end.getFullYear()}`
  if (start.getMonth() !== end.getMonth()) return `${start.getDate()} ${m(start)} – ${end.getDate()} ${m(end)}`
  return `${start.getDate()}–${end.getDate()} ${m(end)}`
}

const PHOTO_TYPES = ['image/jpeg', 'image/png', 'image/webp']
const PHOTO_MAX = 10 * 1024 * 1024

/** Why a chosen file cannot be a cover photo, or null. Checked before anything is read or sent. */
export function photoProblem(file: { type: string; size: number }): string | null {
  if (!PHOTO_TYPES.includes(file.type)) return 'A photo must be a JPEG, PNG or WebP image.'
  if (file.size > PHOTO_MAX) return 'That photo is larger than 10 MB.'
  return null
}
