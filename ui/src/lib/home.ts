// Home: NOVA's Home API (Home Assistant devices, cameras, the action log).

/** `power`: watts from the device's meter, when it has one (a smart plug). */
export type Device = { entity_id: string; domain: string; name: string; area: string | null; state: string; power?: number }
export type Camera = {
  entity_id: string; name: string; area: string | null; state: string
  privacy: boolean; privacy_entity: string | null; ptz: boolean
}
export type HomeStatus = {
  configured: boolean; connected: boolean; url: string; version?: string; location?: string; error?: string
}
export type HomeAction = {
  id: number; created_at: string; actor: 'ui' | 'agent'; run_id: string | null; entity_id: string; service: string
  data: string | null; ok: number; message: string | null
}
export type Hold = { on: boolean; until: number }
export type Direction = 'up' | 'down' | 'left' | 'right'

/** How long a clicked tile keeps its new state while Tuya's cloud catches up. */
export const HOLD_MS = 10000

export function isUnavailable(d: Device): boolean {
  return d.state === 'unavailable' || d.state === 'unknown'
}

export function isOn(d: Device): boolean {
  return d.domain === 'climate' ? d.state !== 'off' && !isUnavailable(d) : d.state === 'on'
}

/**
 * Tuya goes through the cloud, so HA reports the old state for a few seconds after a switch. Show the
 * clicked state until HA agrees or the hold runs out; holds that are settled are removed from `holds`.
 */
/** Below this, a switched-on plug is feeding nothing (the lamp behind it is off at its own switch). */
export const IDLE_W = 1

const watts = (w: number) => (w < 10 ? `${Math.round(w * 10) / 10}` : `${Math.round(w)}`)

/** The tile's state line, and whether it is on while nothing draws power. */
export function tileState(d: Device): { text: string; idle: boolean } {
  if (isUnavailable(d)) return { text: 'Unavailable', idle: false }
  if (!isOn(d)) return { text: 'Off', idle: false }
  if (d.power === undefined || d.power === null) return { text: 'On', idle: false }
  return { text: `On · ${watts(d.power)} W`, idle: d.power < IDLE_W }
}

export function withHolds(devices: Device[], holds: Map<string, Hold>, now: number): Device[] {
  return devices.map((d) => {
    const hold = holds.get(d.entity_id)
    if (!hold) return d
    if (isOn(d) === hold.on || now > hold.until) {
      holds.delete(d.entity_id)
      return d
    }
    return { ...d, state: hold.on ? 'on' : 'off' }
  })
}

/** "turned on", "unlock", … for the activity list. */
export function serviceWord(service: string): string {
  return { turn_on: 'turned on', turn_off: 'turned off', toggle: 'toggled' }[service] ?? service.replace(/_/g, ' ')
}

async function call<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok || data.ok === false) throw new Error(data.error ?? `NOVA's core answered ${response.status}.`)
  return data as T
}

export const homeApi = {
  status: () => call<HomeStatus>('/api/home/status'),
  tiles: () => call<{ devices: Device[]; cameras: Camera[] }>('/api/home/tuya'),
  actions: (limit = 20) => call<{ actions: HomeAction[] }>(`/api/home/actions?limit=${limit}`),
  act: (entityId: string, service: string) =>
    call<{ ok: true; state: string | null }>('/api/home/action', 'POST', { entity_id: entityId, service, actor: 'ui' }),
  connect: (url: string, token: string) => call<{ ok: true }>('/api/home/config', 'POST', { url, token }),
  disconnect: () => call<{ ok: true }>('/api/home/config', 'DELETE', {}),
  ptz: (entityId: string, direction: Direction) =>
    call<{ ok: true }>('/api/home/camera/ptz', 'POST', { entity_id: entityId, direction }),
  liveStart: (entityId: string, offer: string) =>
    call<{ id: string; answer: string; candidates: RTCIceCandidateInit[] }>(
      '/api/home/camera/webrtc', 'POST', { entity_id: entityId, offer }),
  liveStop: (id: string) => fetch(`/api/home/camera/webrtc?id=${encodeURIComponent(id)}`, { method: 'DELETE' }),
  snapshotUrl: (entityId: string, frame: number) =>
    `/api/home/camera/snapshot?entity_id=${encodeURIComponent(entityId)}&f=${frame}`,
}
