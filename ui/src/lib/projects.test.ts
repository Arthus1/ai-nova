import { describe, expect, it } from 'vitest'
import { changeSummary, type ChangeRepo, type ChangeStatus } from './projects'

const repo = (name: string, ahead: number, files: number, code?: number): ChangeRepo => ({
  name, role: '', base: 'main', ahead, has_test: code !== undefined,
  files: Array.from({ length: files }, (_, i) => ({ path: `f${i}`, added: 1, removed: 0 })),
  test: code === undefined ? null : { code, tail: '', at: '' },
})
const status = (repos: ChangeRepo[], state: ChangeStatus['state'] = 'open'): ChangeStatus =>
  ({ id: 'r-1', project: 'p', state, in_place: false, repos })

describe('changeSummary', () => {
  it('says plainly where the change stands', () => {
    expect(changeSummary(status([repo('cli', 0, 0), repo('api', 0, 0)]))).toBe('no changes yet')
    expect(changeSummary(status([repo('cli', 1, 3, 0), repo('api', 2, 2, 0), repo('dash', 0, 0)])))
      .toBe('2 repos changed, 5 files, tests passed')
    expect(changeSummary(status([repo('cli', 1, 1), repo('api', 1, 1, 1)])))
      .toBe('2 repos changed, 2 files, tests failed in api')
    expect(changeSummary(status([repo('cli', 1, 1)]))).toBe('1 repo changed, 1 file')
    expect(changeSummary(status([repo('cli', 1, 1)], 'merged'))).toBe('merged')
    expect(changeSummary(status([repo('cli', 1, 1)], 'discarded'))).toBe('discarded')
    expect(changeSummary({ ...status([repo('cli', 0, 0)]), in_place: true })).toBe('worked in your checkouts, in place')
  })
})
