import { describe, expect, it } from 'vitest'
import { dayName, degrees, localDate, rain, type WeatherDay } from './weather'

const day = (over: Partial<WeatherDay>): WeatherDay => ({
  date: '2026-12-02', offset: 0, condition: 'sunny', words: 'sunny', high: 1, low: -4, precipitation: 0, chance: null, wind: 9, ...over,
})

describe('weather', () => {
  it('names today, tomorrow, then the weekday', () => {
    expect(dayName('2026-12-02', '2026-12-02')).toBe('Today')
    expect(dayName('2026-12-03', '2026-12-02')).toBe('Tomorrow')
    expect(dayName('2026-12-04', '2026-12-02')).toBe('Friday')
  })
  it('rounds degrees and never shows minus zero', () => {
    expect(degrees(-3.8, '°C')).toBe('-4°C')
    expect(degrees(-0.3, '°C')).toBe('0°C')
    expect(degrees(null, '°C')).toBe('–')
  })
  it('says a chance of rain, else the amount, else no rain', () => {
    expect(rain(day({ chance: 70, precipitation: 1 }), 'mm')).toBe('70 % chance of rain')
    expect(rain(day({ precipitation: 3.5 }), 'mm')).toBe('3.5 mm rain or snow')
    expect(rain(day({}), 'mm')).toBe('No rain')
    expect(rain(day({ precipitation: null }), 'mm')).toBe('')
  })
  it('gives the local date', () => {
    expect(localDate(new Date(2026, 11, 2, 23, 30))).toBe('2026-12-02')
  })
})
