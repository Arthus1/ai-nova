// Signed in over the LAN: who this page is, signing out, and going back to the login page.

export type Me = { remote: boolean; signed_in: boolean }

export const sessionApi = {
  me: async (): Promise<Me> => {
    const response = await fetch('/api/auth/me')
    return response.ok ? response.json() : { remote: false, signed_in: false }
  },
  signOut: () => fetch('/api/auth/logout', { method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}' }),
}

/** Where to send the browser when the session ended: the login page, coming back here after. */
export function loginUrl(path: string): string {
  return `/login?next=${encodeURIComponent(path)}`
}

/** On the LAN a 401 means the session ended (expired or signed out elsewhere): go to the login page. */
export function watchSession(win: Pick<Window, 'fetch' | 'location'> = window): void {
  const original = win.fetch.bind(win)
  win.fetch = async (...args: Parameters<typeof fetch>) => {
    const response = await original(...args)
    if (response.status === 401 && !win.location.pathname.startsWith('/login')) {
      win.location.assign(loginUrl(win.location.pathname + win.location.search))
    }
    return response
  }
}
