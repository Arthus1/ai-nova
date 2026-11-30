import { describe, expect, it, vi } from 'vitest'
import { loginUrl, watchSession } from './session'

describe('watchSession', () => {
  it('sends the browser to the login page when the session ended', async () => {
    const assign = vi.fn()
    const win = {
      fetch: vi.fn(async () => new Response('{}', { status: 401 })),
      location: { pathname: '/runs', search: '?x=1', assign },
    } as never
    watchSession(win)
    await (win as { fetch: typeof fetch }).fetch('/api/runs')
    expect(assign).toHaveBeenCalledWith(loginUrl('/runs?x=1'))
  })

  it('leaves other answers alone', async () => {
    const assign = vi.fn()
    const win = { fetch: vi.fn(async () => new Response('{}', { status: 200 })), location: { pathname: '/', search: '', assign } } as never
    watchSession(win)
    await (win as { fetch: typeof fetch }).fetch('/api/runs')
    expect(assign).not.toHaveBeenCalled()
  })
})
