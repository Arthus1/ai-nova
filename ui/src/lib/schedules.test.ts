import { describe, expect, it } from 'vitest'
import { describeCron } from './schedules'

describe('describeCron', () => {
  it.each([
    ['0 */6 * * *', 'every 6 hours'],
    ['0 * * * *', 'every hour'],
    ['*/15 * * * *', 'every 15 minutes'],
    ['30 9 * * mon', 'Mondays at 09:30'],
    ['0 10 * * 1', 'Mondays at 10:00'],
    ['15 8 * * 1-5', 'weekdays at 08:15'],
    ['0 7 * * *', 'every day at 07:00'],
    ['0 11 1 * *', 'on the 1st of each month at 11:00'],
    ['5 4 2,16 * *', '5 4 2,16 * *'],
    ['99 * * * *', '99 * * * *'],
    ['0 25 * * *', '0 25 * * *'],
    ['0 9 32 * *', '0 9 32 * *'],
  ])('%s → %s', (cron, words) => {
    expect(describeCron(cron)).toBe(words)
  })
})
