"""NOVA Kitchen upstream plumbing: pacing, response cache, and error translation."""
import asyncio
import json
import sqlite3
import ssl
import time
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Any

import httpx

CDN_INTERMEDIATE = Path(__file__).parent / "kitchen_certs" / "sectigo-public-server-authentication-ca-dv-r36.pem"


def kitchen_ssl_context() -> ssl.SSLContext:
    """Normal verification, plus the Tecpal CDN's intermediate CA that its servers leave out."""
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        ctx = ssl.create_default_context()
    ctx.load_verify_locations(cafile=str(CDN_INTERMEDIATE))
    return ctx


TTL = {"filters": 7 * 86400, "options": 7 * 86400, "recipe": 86400, "search": 600, "reviews": 3600}


class KitchenError(Exception):
    def __init__(self, status: int, message: str, login_needed: bool = False):
        super().__init__(message)
        self.status = status
        self.message = message
        self.login_needed = login_needed


class Pacer:
    """One upstream call at a time, spaced apart; a call that would wait too long fails with 429."""

    def __init__(self, read_gap: float = 1.0, write_gap: float = 3.0, max_wait: float = 10.0,
                 clock=time.monotonic, sleep=asyncio.sleep):
        self.read_gap, self.write_gap, self.max_wait = read_gap, write_gap, max_wait
        self._clock, self._sleep = clock, sleep
        self._lock = asyncio.Lock()
        self._last_start: float | None = None  # when the last reserved call may start

    @asynccontextmanager
    async def slot(self, write: bool):
        gap = self.write_gap if write else self.read_gap
        now = self._clock()
        start = now if self._last_start is None else max(now, self._last_start + gap)
        if start - now > self.max_wait:
            raise KitchenError(429, "The kitchen is busy; try again in a few seconds.")
        self._last_start = start  # reserve synchronously, so queued callers see each other
        async with self._lock:
            delay = start - self._clock()
            if delay > 0:
                await self._sleep(delay)
            yield


class KitchenCache:
    def __init__(self, db: sqlite3.Connection, clock=time.time):
        self._db, self._clock = db, clock

    def get(self, key: str, ttl_s: float) -> Any | None:
        row = self._db.execute("SELECT value, fetched_at FROM kitchen_cache WHERE key=?", (key,)).fetchone()
        if row is None or self._clock() - row["fetched_at"] > ttl_s:
            return None
        try:
            return json.loads(row["value"])
        except ValueError:
            return None

    def put(self, key: str, value: Any) -> None:
        self._db.execute("INSERT OR REPLACE INTO kitchen_cache(key, value, fetched_at) VALUES(?,?,?)",
                         (key, json.dumps(value), self._clock()))
        self._db.commit()

    def drop(self, prefix: str) -> None:
        escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        self._db.execute("DELETE FROM kitchen_cache WHERE key LIKE ? ESCAPE '\\'", (escaped + "%",))
        self._db.commit()


# Error translation ported from Unofficial-Monsieur-Cuisine-MCP (Apache-2.0),
# recipes/client.py: _api_error_message and _raise_for_mc_status.
def _api_error_message(response: httpx.Response) -> str | None:
    """The mc-api's own message from a JSON body ({"code":40008,"message":"Invalid category"}), if any."""
    if "json" not in response.headers.get("content-type", "").lower():
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    if isinstance(body, dict) and body.get("message"):
        code = body.get("code")
        suffix = f" (code {code})" if code not in (None, 0) else ""
        return f"{body['message']}{suffix}"
    return None


def raise_for_upstream(response: httpx.Response, context: str) -> None:
    code = response.status_code
    if code < 400:
        return
    message = _api_error_message(response)
    if code == 429:
        raise KitchenError(429, "Monsieur Cuisine asked us to slow down; wait a minute." + (f" ({message})" if message else ""))
    if code == 409:
        raise KitchenError(409, f"{context} conflicts with the current state at Monsieur Cuisine." + (f" ({message})" if message else ""))
    if message:
        raise KitchenError(404 if code == 404 else 502, f"{context} failed ({code}): {message}")
    if code in (401, 403):
        raise KitchenError(403, "The Lidl session expired; log in again.", login_needed=True)
    if code == 404:
        raise KitchenError(404, f"{context}: not found.")
    if code >= 500:
        extra = " A create may have succeeded, check before retrying." if response.request.method == "POST" else ""
        raise KitchenError(502, f"{context} hit a server error at Monsieur Cuisine ({code}); retry shortly.{extra}")
    raise KitchenError(502, f"{context} failed ({code}).")


def json_or_error(response: httpx.Response, context: str) -> dict:
    raise_for_upstream(response, context)
    try:
        body = response.json()
    except ValueError:
        raise KitchenError(502, f"{context}: Monsieur Cuisine answered with something that is not JSON.") from None
    if not isinstance(body, dict):
        raise KitchenError(502, f"{context}: Monsieur Cuisine answered with something unexpected.")
    return body
