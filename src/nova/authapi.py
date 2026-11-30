"""Sign in on the LAN listener: the login page, /api/auth/*, and NOVA's CA certificate for devices."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from . import auth, tls
from .config import Config

LOGIN_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in · NOVA</title>
<style>
:root { color-scheme: dark; --ink:#e9e6f5; --haze:#a7a2c2; --gold:#f2c14e; --night:#0d0b1a; --dusk:#191632; --rim:#2c2850; --alarm:#ff7a85; }
* { box-sizing: border-box; }
body { margin:0; min-height:100vh; display:grid; place-items:center; background:var(--night); color:var(--ink);
  font: 16px/1.5 system-ui, sans-serif; padding: 16px; }
main { width:100%; max-width:22rem; display:grid; gap:1rem; }
h1 { margin:0; font-size:1.6rem; letter-spacing:0.08em; }
p { margin:0; color:var(--haze); font-size:0.9rem; }
form { display:grid; gap:0.6rem; }
input { background:var(--dusk); color:var(--ink); border:1px solid var(--rim); border-radius:8px; padding:0.75rem 0.9rem; font:inherit; }
input:focus-visible { outline:2px solid var(--gold); outline-offset:1px; }
button { background:var(--gold); color:#1b1500; border:0; border-radius:8px; padding:0.75rem; font:inherit; font-weight:600; cursor:pointer; }
button:disabled { opacity:0.6; cursor:default; }
#error { color:var(--alarm); min-height:1.5em; }
a { color:var(--haze); }
</style></head>
<body><main>
<h1>NOVA</h1>
<p>Sign in to use NOVA from this device.</p>
<form id="login">
<label for="password" style="position:absolute;left:-9999px">Password</label>
<input id="password" type="password" autocomplete="current-password" placeholder="Password" required autofocus>
<button type="submit">Sign in</button>
<p id="error" role="alert"></p>
</form>
<p>First time on this device? <a href="/nova-ca.pem" download="nova-ca.pem">Get NOVA's certificate</a> and install it
as a trusted CA, so the browser stops warning about this address.</p>
</main><script src="/login.js"></script></body></html>
"""

LOGIN_JS = """const form = document.getElementById('login')
const error = document.getElementById('error')
form.addEventListener('submit', async (event) => {
  event.preventDefault()
  const button = form.querySelector('button')
  button.disabled = true
  error.textContent = ''
  try {
    const response = await fetch('/api/auth/login', {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ password: document.getElementById('password').value }),
    })
    if (response.ok) {
      const next = new URLSearchParams(location.search).get('next') || '/'
      location.replace(next.startsWith('/') && !next.startsWith('//') ? next : '/')
      return
    }
    error.textContent = (await response.json().catch(() => ({}))).error || 'Sign in failed.'
  } catch {
    error.textContent = 'NOVA did not answer. Check that you are on the home network.'
  }
  button.disabled = false
})
"""


def router(cfg: Config, sessions: auth.Sessions, limiter: auth.Limiter, is_remote) -> APIRouter:
    api = APIRouter()

    @api.get("/login")
    async def login_page():
        return HTMLResponse(LOGIN_HTML, headers={"Cache-Control": "no-store"})

    @api.get("/login.js")
    async def login_js():
        return Response(LOGIN_JS, media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @api.get("/nova-ca.pem")
    async def ca_certificate():
        path = tls.files(cfg).ca
        if not path.is_file():
            return JSONResponse({"error": "NOVA has no certificate yet"}, status_code=404)
        return Response(path.read_bytes(), media_type="application/x-x509-ca-cert",
                        headers={"Content-Disposition": 'attachment; filename="nova-ca.pem"'})

    @api.post("/api/auth/login")
    async def login(request: Request):
        address = request.client.host if request.client else "unknown"
        if not auth.has_password(cfg):
            return JSONResponse({"error": "No password is set. On the NOVA machine run: nova password"}, status_code=503)
        if not limiter.allowed(address):
            return JSONResponse({"error": "Too many wrong passwords. Try again in 15 minutes."}, status_code=429)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        password = body.get("password") if isinstance(body, dict) else None
        if not isinstance(password, str) or not auth.check_password(cfg, password):
            limiter.failed(address)
            return JSONResponse({"error": "That password is not right."}, status_code=401)
        limiter.succeeded(address)
        token = sessions.create(request.headers.get("user-agent", ""), address)
        response = JSONResponse({"ok": True})
        response.set_cookie(auth.COOKIE, token, max_age=cfg.remote_session_days * 86400, path="/",
                            secure=True, httponly=True, samesite="strict")
        return response

    @api.post("/api/auth/logout")
    async def logout(request: Request):
        token = request.cookies.get(auth.COOKIE)
        if token:
            sessions.end(token)
        response = JSONResponse({"ok": True})
        response.delete_cookie(auth.COOKIE, path="/", secure=True, httponly=True, samesite="strict")
        return response

    @api.get("/api/auth/me")
    async def me(request: Request):
        remote = is_remote(request.scope)
        return {"remote": remote, "signed_in": remote and sessions.valid(request.cookies.get(auth.COOKIE))}

    return api
