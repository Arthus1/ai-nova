"""NOVA Kitchen: the Lidl / Monsieur Cuisine session (manual login in a real browser) and HAR discovery.

Ported from pgreda's Unofficial-Monsieur-Cuisine-MCP `auth.py` (Apache-2.0): the Chrome-then-Chromium launch,
the anti-automation flag, stale-cookie clearing, cookie polling and the login recorder.
No credentials are handled here: the owner logs in by hand. Cookie values are never logged or returned.
"""
import asyncio
import json
import os
import re
import time
from collections.abc import Awaitable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

from .config import Config
from .kitchenhttp import KitchenError

SESSION_COOKIE_PREFIXES = ("wordpress_logged_in_", "lidl_sso_id_token")
LOGIN_URL = "https://www.monsieur-cuisine.com/{prefix}/require-login"
MC_DOMAIN = "monsieur-cuisine.com"
SSO_DOMAIN = "accounts.lidl.com"
RECHECK_AFTER_S = 600
MARK_REWRITE_S = 60
ANTI_AUTOMATION_ARGS = ["--disable-blink-features=AutomationControlled"]
SECRET_HEADERS = {"cookie", "set-cookie", "authorization", "x-csrf-token", "x-xsrf-token"}
KEEP_DOMAINS = ("monsieur-cuisine.com", "tecpal.com")
SENSITIVE_KEY = re.compile(r"token|email|phone|password|secret|session|address", re.I)
QUERY_KEY = re.compile(SENSITIVE_KEY.pattern + r"|^(code|state|nonce)$", re.I)
HEADER_KEY = re.compile(SENSITIVE_KEY.pattern + r"|auth|api-?key", re.I)
REDACTED = "<redacted>"
MAX_RECORDED = 400

_login_running = False


class LoginFailedError(RuntimeError):
    """The manual login did not produce a session; details are in last-login.log."""


def _on_domain(host: str, domain: str) -> bool:
    host = host.lstrip(".").lower()
    return host == domain or host.endswith("." + domain)


def _in_mc(domain: str) -> bool:
    return _on_domain(domain, MC_DOMAIN)


def _no_query(url: str) -> str:
    try:
        return urlsplit(url)._replace(query="", fragment="").geturl()
    except ValueError:
        return url.split("?")[0]


def _private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    path.chmod(0o600)


class Session:
    def __init__(self, cfg: Config, clock=time.time):
        self.cfg, self._clock = cfg, clock
        self.state_path = cfg.kitchen_dir / "storage_state.json"
        self.profile_dir = cfg.kitchen_dir / "profile"
        self._meta = cfg.kitchen_dir / "session.json"
        self._state: str | None = None
        self._checked_at: float | None = None
        self._load_meta()

    def _load_meta(self) -> None:
        try:
            data = json.loads(self._meta.read_text())
            self._state, self._checked_at = data.get("state"), data.get("checked_at")
        except (OSError, ValueError, AttributeError):
            pass

    def has_saved(self) -> bool:
        return self.state_path.exists()

    def cookies(self) -> dict[str, str]:
        if not self.has_saved():
            raise KitchenError(403, "Not logged in to Monsieur Cuisine; log in first.", login_needed=True)
        try:
            state = json.loads(self.state_path.read_text())
            return {c["name"]: c["value"] for c in state.get("cookies", []) if _in_mc(c["domain"])}
        except (OSError, ValueError, KeyError, TypeError):
            raise KitchenError(403, "Not logged in to Monsieur Cuisine; log in first.", login_needed=True) from None

    def status(self) -> dict:
        self._load_meta()
        if not self.has_saved():
            state = "never"
        else:
            state = self._state if self._state in ("logged_in", "expired") else "unknown"
        return {"state": state, "checked_at": self._checked_at if state != "never" else None,
                "login_running": _login_running}

    def mark(self, state: str) -> None:
        now = self._clock()
        if state == self._state and self._checked_at is not None and 0 <= now - self._checked_at < MARK_REWRITE_S:
            return  # nothing changed worth a file write
        self._state, self._checked_at = state, now
        self._write_meta()

    def touch(self) -> None:
        """Record that a check was attempted without changing the state."""
        self._checked_at = self._clock()
        self._write_meta()

    def _write_meta(self) -> None:
        _private_dir(self.cfg.kitchen_dir)
        _write_private(self._meta, json.dumps({"state": self._state, "checked_at": self._checked_at}))

    def needs_check(self) -> bool:
        self._load_meta()
        return self._checked_at is None or self._clock() - self._checked_at > RECHECK_AFTER_S


class _Recorder:
    """A timestamped trace of a manual login. Records no bodies, no cookie values."""

    def __init__(self) -> None:
        self._start = time.monotonic()
        self.navigations: list[str] = []
        self.console: list[str] = []
        self.errors: list[str] = []
        self.responses: list[str] = []
        self.screens: list[str] = []
        self.cookie_names: list[str] = []
        self.last_snapshot = ""

    def _add(self, bucket: list[str], line: str) -> None:
        if len(bucket) < MAX_RECORDED:
            bucket.append(f"[{time.monotonic() - self._start:8.2f}s] {line}")

    async def snapshot(self, page) -> None:
        try:
            text = await page.evaluate("() => document.body ? document.body.innerText.trim().slice(0, 800) : ''")
        except Exception:
            return
        if text and text != self.last_snapshot:
            self.last_snapshot = text
            body = "\n".join(f"    {ln}" for ln in text.splitlines() if ln.strip())
            self._add(self.screens, f"--- screen ---\n{body}")

    def attach(self, page) -> None:
        page.on("framenavigated", lambda f: self._add(self.navigations, _no_query(f.url)) if f is page.main_frame else None)
        page.on("console", lambda m: self._add(self.console, f"{m.type}: {m.text}")
                if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: self._add(self.errors, str(e)))
        page.on("response", self._on_response)

    def _on_response(self, response) -> None:
        url = response.url
        if SSO_DOMAIN not in url and MC_DOMAIN not in url:
            return
        url = _no_query(url)
        method = response.request.method
        if method == "GET" and response.status < 400:
            return
        self._add(self.responses, f"{method} {response.status} {url}")

    def write(self, path: Path, *, outcome: str, browser: str, final_url: str) -> None:
        sections = [
            "Monsieur Cuisine login diagnostics",
            f"when:     {datetime.now().isoformat(timespec='seconds')}",
            f"outcome:  {outcome}",
            f"browser:  {browser}",
            f"last URL: {final_url}",
            f"cookies at the end (names only): {', '.join(self.cookie_names) or '(none)'}",
            "", "This file records no passwords, cookie values or request/response bodies.", "",
            "== main-frame navigations ==", *(self.navigations or ["  (none)"]), "",
            "== requests to Lidl / Monsieur Cuisine (submits and failures) ==", *(self.responses or ["  (none)"]), "",
            "== page errors ==", *(self.errors or ["  (none)"]), "",
            "== console errors and warnings ==", *(self.console or ["  (none)"]), "",
            "== screens shown, in order ==", *(self.screens or ["  (none captured)"]), "",
        ]
        try:
            _write_private(path, "\n".join(sections))
        except OSError:
            pass


@asynccontextmanager
async def _real_playwright():
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        yield p


def _not_installed(exc: Exception) -> bool:
    msg = str(exc)
    return "is not found" in msg or "Executable doesn't exist" in msg


def _cached_chromium() -> Path | None:
    """The newest Chromium already in Playwright's cache (its revision may differ from the one this version wants)."""
    found = []
    for exe in (Path.home() / ".cache" / "ms-playwright").glob("chromium-*/chrome-linux*/chrome"):
        m = re.search(r"chromium-(\d+)", str(exe.parent.parent.name))
        if m and exe.is_file():
            found.append((int(m.group(1)), exe))
    return max(found)[1] if found else None


async def _launch(playwright, cfg: Config, **extra):
    """Real Google Chrome first (an ordinary fingerprint matters to the Lidl bot protection), then bundled
    Chromium, then any Chromium in Playwright's cache. Falls back only when a browser is not installed."""
    session = Session(cfg)
    _private_dir(cfg.kitchen_dir)
    _private_dir(session.profile_dir)
    options = {"user_data_dir": str(session.profile_dir), "headless": False, "args": ANTI_AUTOMATION_ARGS,
               "bypass_csp": True, "locale": cfg.kitchen_language, "no_viewport": True, **extra}
    attempts = [("chrome", {"channel": "chrome"}), ("chromium", {})]
    for name, more in attempts:
        try:
            return await playwright.chromium.launch_persistent_context(**more, **options), name
        except Exception as exc:
            if not _not_installed(exc):
                raise LoginFailedError(f"The browser could not start ({type(exc).__name__}).") from None
    exe = _cached_chromium()
    if exe is not None:
        try:
            return await playwright.chromium.launch_persistent_context(executable_path=str(exe), **options), "chromium-cache"
        except Exception as exc:
            if not _not_installed(exc):
                raise LoginFailedError(f"The browser could not start ({type(exc).__name__}).") from None
    raise LoginFailedError("No browser found: install Google Chrome, or run `uv run playwright install chromium`.")


async def _clear_stale_session(context) -> None:
    """Drop old MC auth cookies from the persistent profile, so the poll doesn't accept them at once."""
    for c in await context.cookies():
        if _in_mc(c["domain"]) and c["name"].startswith((*SESSION_COOKIE_PREFIXES, "wordpress_sec_")):
            await context.clear_cookies(name=c["name"], domain=c["domain"])


def _has_session_cookie(cookies: list[dict]) -> bool:
    return any(_in_mc(c["domain"]) and c["name"].startswith(SESSION_COOKIE_PREFIXES) for c in cookies)


def _final_url(page) -> str:
    try:
        return page.url
    except Exception:
        return "(page closed)"


async def _wait_for_session(context, page, rec: _Recorder, timeout_s: float, poll_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    reached_sso = False
    while True:
        if page.is_closed():
            raise LoginFailedError("The login window was closed before the login finished. "
                                   "Run the command again and leave the window open until the page reloads.")
        try:
            cookies = await context.cookies()
            rec.cookie_names = sorted({c["name"] for c in cookies})
            if _has_session_cookie(cookies):
                return
            url = page.url
            await rec.snapshot(page)
        except Exception as exc:
            raise LoginFailedError("The login browser closed unexpectedly before the login finished.") from exc
        reached_sso = reached_sso or SSO_DOMAIN in url
        if time.monotonic() > deadline:
            raise LoginFailedError(
                f"No session appeared within {timeout_s / 60:g} minutes"
                + (" - the login page was reached, but the login never completed." if reached_sso
                   else " - the Lidl login page was never reached."))
        await asyncio.sleep(poll_s)


async def login_interactive(cfg: Config, *, playwright_factory=None, timeout_s: float = 600,
                            poll_s: float = 2.0) -> None:
    global _login_running
    factory = playwright_factory or _real_playwright
    session = Session(cfg)
    prefix = cfg.kitchen_language.split("-")[0].lower()
    log_path = cfg.kitchen_dir / "last-login.log"
    rec = _Recorder()
    browser, page = "(none)", None
    _login_running = True
    try:
        async with factory() as playwright:
            try:
                context, browser = await _launch(playwright, cfg)
            except LoginFailedError as exc:
                rec.write(log_path, outcome=str(exc), browser=browser, final_url="(none)")
                session.state_path.unlink(missing_ok=True)
                raise
            try:
                await _clear_stale_session(context)
                context.on("page", rec.attach)
                page = context.pages[0] if context.pages else await context.new_page()
                rec.attach(page)
                await page.goto(LOGIN_URL.format(prefix=prefix), wait_until="domcontentloaded", timeout=45000)
                await _wait_for_session(context, page, rec, timeout_s, poll_s)
                fd = os.open(session.state_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                os.close(fd)
                await context.storage_state(path=str(session.state_path))
                session.state_path.chmod(0o600)
                session.mark("logged_in")
            except Exception as exc:
                failed = exc if isinstance(exc, LoginFailedError) else LoginFailedError(
                    f"The login browser failed ({type(exc).__name__}).")
                rec.write(log_path, outcome=str(failed), browser=browser,
                          final_url=_final_url(page) if page else "(none)")
                session.state_path.unlink(missing_ok=True)
                raise failed from None
            finally:
                try:
                    await context.close()
                except Exception:
                    pass
    finally:
        _login_running = False


def _redact(value):
    if isinstance(value, dict):
        return {k: (REDACTED if v is not None and SENSITIVE_KEY.search(k) else _redact(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


def _redact_json_text(text: str) -> str | None:
    """Redacted JSON text, or None when it isn't JSON (such bodies are dropped, they may hold tokens)."""
    try:
        return json.dumps(_redact(json.loads(text)))
    except ValueError:
        return None


def _redact_form(text: str) -> str | None:
    pairs = parse_qsl(text, keep_blank_values=True)
    if not pairs or "=" not in text:
        return None
    return urlencode([(k, REDACTED if SENSITIVE_KEY.search(k) else v) for k, v in pairs])


def _redact_url(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return _no_query(url)
    pairs = [(k, REDACTED if QUERY_KEY.search(k) else v) for k, v in parse_qsl(parts.query, keep_blank_values=True)]
    return parts._replace(query=urlencode(pairs), fragment="").geturl()


def _scrub_entry(entry: dict) -> None:
    req, resp = entry.get("request", {}), entry.get("response", {})
    try:
        host = urlsplit(req.get("url", "")).hostname or ""
    except ValueError:
        host = ""
    trusted = any(_on_domain(host, d) for d in KEEP_DOMAINS)
    for part in (req, resp):
        if "headers" in part:
            part["headers"] = [h for h in part["headers"] if h.get("name", "").lower() not in SECRET_HEADERS
                               and not HEADER_KEY.search(h.get("name", ""))]
            for h in part["headers"]:
                if h.get("name", "").lower() in ("location", "referer") and isinstance(h.get("value"), str):
                    h["value"] = _no_query(h["value"])
        if "cookies" in part:
            part["cookies"] = []
    if "redirectURL" in resp:
        resp["redirectURL"] = _no_query(resp["redirectURL"])
    content = resp.get("content")
    post = req.get("postData")
    if not trusted:
        req["url"] = _no_query(req.get("url", ""))
        if "queryString" in req:
            req["queryString"] = []
        req.pop("postData", None)
        if isinstance(content, dict):
            content.pop("text", None)
            content.pop("encoding", None)
        return
    if "url" in req:
        req["url"] = _redact_url(req["url"])
    for q in req.get("queryString") or []:
        if QUERY_KEY.search(q.get("name", "")):
            q["value"] = REDACTED
    if isinstance(post, dict):
        text = post.get("text")
        if isinstance(text, str):
            new = _redact_json_text(text) or _redact_form(text)
            if new is None:
                post.pop("text")
            else:
                post["text"] = new
        for prm in post.get("params") or []:
            if SENSITIVE_KEY.search(prm.get("name", "")):
                prm["value"] = REDACTED
    if isinstance(content, dict) and "text" in content:
        new = None if content.get("encoding") else _redact_json_text(content["text"])
        if new is None:
            content.pop("text")
            content.pop("encoding", None)
        else:
            content["text"] = new


def scrub_har(src: Path, dst: Path) -> None:
    har = json.loads(src.read_text())
    for entry in har.get("log", {}).get("entries", []):
        _scrub_entry(entry)
    _write_private(dst, json.dumps(har))


JSON_OR_FORM = re.compile(r"json|x-www-form-urlencoded", re.I)
MAX_BODY_BYTES = 1_000_000


def _har_headers(headers) -> list[dict]:
    return [{"name": k, "value": v} for k, v in (headers or {}).items()]


class _HarRecorder:
    """Builds HAR 1.2 entries in memory from context events. Playwright's own record_har_path is only written when
    the tool closes the context, which never happens when the user closes the browser window."""

    def __init__(self) -> None:
        self.entries: list[dict] = []
        self._tasks: set[asyncio.Task] = set()

    def attach(self, context) -> None:
        context.on("requestfinished", lambda request: self._spawn(self._record(request, failed=False)))
        context.on("requestfailed", lambda request: self._spawn(self._record(request, failed=True)))

    def _spawn(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self, timeout_s: float = 5.0) -> None:
        if self._tasks:
            await asyncio.wait(list(self._tasks), timeout=timeout_s)

    async def _record(self, request, *, failed: bool) -> None:
        try:
            await self._record_inner(request, failed)
        except Exception:
            pass  # the browser may be gone; a missing entry is fine

    async def _record_inner(self, request, failed: bool) -> None:
        now = time.time()
        started, elapsed = now, 0.0
        timing = getattr(request, "timing", None)
        if isinstance(timing, dict) and timing.get("startTime"):
            started = timing["startTime"] / 1000
            end = timing.get("responseEnd")
            if isinstance(end, (int, float)) and end > 0:
                elapsed = float(end)
        url = request.url
        req = {"method": request.method, "url": url, "httpVersion": "HTTP/1.1", "cookies": [],
               "headers": _har_headers(request.headers),
               "queryString": [{"name": k, "value": v} for k, v in parse_qsl(urlsplit(url).query, keep_blank_values=True)],
               "headersSize": -1, "bodySize": -1}
        body = request.post_data
        if body:
            req["postData"] = {"mimeType": (request.headers or {}).get("content-type", ""), "text": body}
        response = None
        if not failed:
            try:
                response = await request.response()
            except Exception:
                response = None
        if response is None:
            resp = {"status": 0, "statusText": "", "httpVersion": "HTTP/1.1", "cookies": [], "headers": [],
                    "content": {"size": 0, "mimeType": ""}, "redirectURL": "", "headersSize": -1, "bodySize": -1}
        else:
            try:
                headers = response.headers or {}
            except Exception:
                headers = {}
            mime = headers.get("content-type", "")
            content = {"size": 0, "mimeType": mime}
            declared = headers.get("content-length", "")
            if JSON_OR_FORM.search(mime) and not (declared.isdigit() and int(declared) > MAX_BODY_BYTES):
                try:
                    text = await response.text()
                except Exception:
                    text = None
                if text is not None and len(text) <= MAX_BODY_BYTES:
                    content["text"] = text
                    content["size"] = len(text)
            try:
                status, status_text = response.status, response.status_text
            except Exception:
                status, status_text = 0, ""
            resp = {"status": status, "statusText": status_text, "httpVersion": "HTTP/1.1",
                    "cookies": [], "headers": _har_headers(headers), "content": content,
                    "redirectURL": headers.get("location", ""), "headersSize": -1, "bodySize": -1}
        self.entries.append({"startedDateTime": datetime.fromtimestamp(started).astimezone().isoformat(),
                             "time": elapsed, "request": req, "response": resp, "cache": {}, "timings": {}})

    def write(self, path: Path) -> None:
        entries = sorted(self.entries, key=lambda e: e["startedDateTime"])
        har = {"log": {"version": "1.2", "creator": {"name": "nova-kitchen", "version": "1"}, "entries": entries}}
        _write_private(path, json.dumps(har))


async def discover(cfg: Config, *, playwright_factory=None, done: Awaitable | None = None,
                   _start_url: str | None = None) -> Path:
    """Browse with the saved session until the window closes or `done` resolves (Enter in the terminal)."""
    factory = playwright_factory or _real_playwright
    raw = cfg.kitchen_dir / "discovery-raw.har"
    out = cfg.kitchen_dir / "discovery.har"
    prefix = cfg.kitchen_language.split("-")[0].lower()
    recorder = _HarRecorder()
    raw.unlink(missing_ok=True)  # a stale file from an earlier run must not be mistaken for this recording
    try:
        try:
            async with factory() as playwright:
                context, _ = await _launch(playwright, cfg)
                closed = asyncio.Event()
                context.on("close", lambda *_: closed.set())
                recorder.attach(context)
                waiters = [asyncio.ensure_future(closed.wait())]
                if done is not None:
                    async def wait_done():  # our own task: cancelling it must not cancel the caller's future
                        await asyncio.shield(asyncio.ensure_future(done))

                    waiters.append(asyncio.ensure_future(wait_done()))
                try:
                    page = context.pages[0] if context.pages else await context.new_page()
                    await page.goto(_start_url or f"https://www.monsieur-cuisine.com/{prefix}/",
                                    wait_until="domcontentloaded", timeout=45000)
                    await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for w in waiters:
                        w.cancel()
                    try:
                        await context.close()
                    except Exception:
                        pass
                    await recorder.drain()
                    if recorder.entries:
                        recorder.write(raw)
        except LoginFailedError:
            raise
        except Exception as exc:
            raise LoginFailedError(f"The discovery browser failed ({type(exc).__name__}).") from None
        if not raw.exists():
            raise LoginFailedError("The browser left no recording; run discover again and browse before closing.")
        try:
            scrub_har(raw, out)
        except Exception as exc:
            out.unlink(missing_ok=True)
            raise LoginFailedError(f"The recording could not be cleaned ({type(exc).__name__}); it was deleted.") from None
    finally:
        raw.unlink(missing_ok=True)
    return out
