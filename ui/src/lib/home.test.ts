import { describe, expect, it } from 'vitest'
import { isOn, isUnavailable, serviceWord, tileState, withHolds, type Device, type Hold } from './home'

const device = (over: Partial<Device>): Device => ({
  entity_id: 'switch.a', domain: 'switch', name: 'A', area: null, state: 'off', ...over,
})

describe('isOn', () => {
  it('reads switches and lights by on/off', () => {
    expect(isOn(device({ state: 'on' }))).toBe(true)
    expect(isOn(device({ state: 'off' }))).toBe(false)
    expect(isOn(device({ state: 'unavailable' }))).toBe(false)
  })
  it('reads a thermostat as on in any mode but off', () => {
    expect(isOn(device({ domain: 'climate', state: 'heat' }))).toBe(true)
    expect(isOn(device({ domain: 'climate', state: 'off' }))).toBe(false)
    expect(isOn(device({ domain: 'climate', state: 'unknown' }))).toBe(false)
  })
  it('knows an unavailable device', () => {
    expect(isUnavailable(device({ state: 'unknown' }))).toBe(true)
    expect(isUnavailable(device({ state: 'on' }))).toBe(false)
  })
})

describe('withHolds', () => {
  it('shows the clicked state until Home Assistant agrees', () => {
    const holds = new Map<string, Hold>([['switch.a', { on: true, until: 2000 }]])
    expect(withHolds([device({ state: 'off' })], holds, 1000)[0].state).toBe('on')
    expect(holds.has('switch.a')).toBe(true)
    expect(withHolds([device({ state: 'on' })], holds, 1500)[0].state).toBe('on')
    expect(holds.has('switch.a')).toBe(false) // settled
  })
  it('gives up when the hold runs out', () => {
    const holds = new Map<string, Hold>([['switch.a', { on: true, until: 2000 }]])
    expect(withHolds([device({ state: 'off' })], holds, 2500)[0].state).toBe('off')
    expect(holds.size).toBe(0)
  })
  it('leaves other devices alone', () => {
    const holds = new Map<string, Hold>()
    const list = [device({ entity_id: 'switch.b', state: 'on' })]
    expect(withHolds(list, holds, 0)).toEqual(list)
  })
})

describe('serviceWord', () => {
  it('says what happened', () => {
    expect(serviceWord('turn_on')).toBe('turned on')
    expect(serviceWord('set_temperature')).toBe('set temperature')
  })
})

describe('tileState', () => {
  const dev = (state: string, power?: number): Device => ({ entity_id: 'switch.x', domain: 'switch', name: 'X', area: null, state, power })
  it('shows the watts a plug draws, and flags on-but-idle', () => {
    expect(tileState(dev('on', 0))).toEqual({ text: 'On · 0 W', idle: true })
    expect(tileState(dev('on', 0.4))).toEqual({ text: 'On · 0.4 W', idle: true })
    expect(tileState(dev('on', 7.5))).toEqual({ text: 'On · 7.5 W', idle: false })
    expect(tileState(dev('on', 123.4))).toEqual({ text: 'On · 123 W', idle: false })
  })
  it('leaves devices without a meter, off ones and unavailable ones as they were', () => {
    expect(tileState(dev('on'))).toEqual({ text: 'On', idle: false })
    expect(tileState(dev('off', 0))).toEqual({ text: 'Off', idle: false })
    expect(tileState(dev('unavailable', 0))).toEqual({ text: 'Unavailable', idle: false })
  })
})
