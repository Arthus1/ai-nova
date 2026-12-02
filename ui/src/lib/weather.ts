// The weather card's data: GET /api/home/weather (Home Assistant's weather entity, read by the core).

export type WeatherDay = {
  date: string; offset: number; condition: string; words: string  // offset: days from today
  high: number | null; low: number | null; precipitation: number | null; chance: number | null; wind: number | null
}
export type Weather = {
  entity_id: string; name: string
  now: { condition: string; words: string; temperature: number | null; humidity: number | null; wind: number | null }
  units: { temperature: string; wind: string; precipitation: string }
  days: WeatherDay[]
  source: string
}

/** null: nothing to show (the Home module is off, HA is not connected or has no weather entity). */
export async function loadWeather(): Promise<Weather | null> {
  try {
    const r = await fetch('/api/home/weather')
    if (!r.ok) return null
    return ((await r.json()) as { weather: Weather | null }).weather
  } catch {
    return null
  }
}

export function degrees(value: number | null, unit: string): string {
  return value === null ? '–' : `${Math.round(value) === 0 ? 0 : Math.round(value)}${unit}`
}

/** "Today", "Tomorrow", then the weekday; `today` is the local date as YYYY-MM-DD. */
export function dayName(date: string, today: string): string {
  const days = Math.round((Date.parse(`${date}T12:00:00`) - Date.parse(`${today}T12:00:00`)) / 86_400_000)
  if (days === 0) return 'Today'
  if (days === 1) return 'Tomorrow'
  return new Date(`${date}T12:00:00`).toLocaleDateString('en', { weekday: 'long' })  // NOVA speaks English
}

/** The rain line for a day: a chance when HA gives one, else the amount; '' when there is none. */
export function rain(day: WeatherDay, unit: string): string {
  if (day.chance !== null && day.chance >= 30) return `${Math.round(day.chance)} % chance of rain`
  if (day.precipitation) return `${day.precipitation} ${unit} rain or snow`
  return day.precipitation === 0 ? 'No rain' : ''
}

export function localDate(now: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}
