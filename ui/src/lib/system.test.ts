import { describe, expect, it } from 'vitest'
import { bytes, untilText, uptime, verdictTitle } from './system'

describe('system formatting', () => {
  it('uptime in the largest two units', () => {
    expect(uptime(45)).toBe('45 s')
    expect(uptime(3 * 3600 + 120)).toBe('3 h 2 min')
    expect(uptime(20 * 86400 + 3 * 3600 + 59)).toBe('20 d 3 h')
  })
  it('bytes', () => {
    expect(bytes(512)).toBe('512 B')
    expect(bytes(16_384_000_000)).toBe('15.3 GB')
  })
  it('until a time', () => {
    const now = new Date('2026-11-24T12:00:00Z')
    expect(untilText('2026-11-24T15:30:00Z', now)).toBe('in 3 h 30 min')
    expect(untilText('2026-11-24T12:00:30Z', now)).toBe('in under a minute')
    expect(untilText('2026-11-24T11:00:00Z', now)).toBe('due now')
    expect(untilText(null, now)).toBe('—')
  })
  it('one line for the verdict', () => {
    expect(verdictTitle({ status: 'ok', reasons: [] })).toBe('All good')
    expect(verdictTitle({ status: 'warn', reasons: [{ level: 'warn', text: 'x' }] })).toBe('1 thing needs a look')
    expect(verdictTitle({ status: 'error', reasons: [{ level: 'error', text: 'x' }, { level: 'warn', text: 'y' }] }))
      .toBe('1 problem, 1 thing to look at')
  })
})
