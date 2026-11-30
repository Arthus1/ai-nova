"""The only way out of the core.

Every outbound HTTP call names a registered reason and is logged with its host,
so a turn can prove where it went (`nova drill`).
"""

from __future__ import annotations

from contextvars import ContextVar
import ipaddress

import httpx

# reason -> what the call is for. The drill's "honest list" is read from here.
REASONS: dict[str, str] = {
    "brain.chat": "ask the live model for an answer",
    "brain.status": "check whether the live model is installed and loaded",
    "brain.load": "load the live model into memory",
    "brain.claude": "ask Claude through the Claude Code CLI (the CLI opens the connection)",
    "home.ha": "read or control a device through Home Assistant on this machine",
    "home.tuya": "pan or tilt a Tuya camera through Tuya's cloud (Home Assistant cannot)",
    "jev.decide": "ask TypeSafe's Jev a typed question about a run (where it starts, whether it needs a look)",
    "jev.command": "ask TypeSafe's Jev which command a chat sentence is (the sentence only, never notes or history)",
    "kitchen.public": "read public Monsieur Cuisine recipes and their images (Tecpal)",
    "kitchen.account": "act on your Monsieur Cuisine account (favorites, your recipes, photo upload)",
    "player.youtube": "search YouTube and stream what plays (yt-dlp and mpv open the connections)",
    "voice.models": "download speech models (Whisper, piper voices) from Hugging Face on the first start of voice",
    "connections.check": "check that a local service NOVA depends on answers (Connections room)",
}


def is_loopback(host: str) -> bool:
    host = host.strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# A turn that must not show up in the shared log (a spoken turn: `nova drill` and preflight read the log
# of the turn they just made themselves) notes its connections in a list of its own.
_OWN_LOG: ContextVar[list | None] = ContextVar("nova_own_log", default=None)


def own_log() -> list[dict]:
    """From here on, this task's connections are noted in the list returned, not in the shared log."""
    log: list[dict] = []
    _OWN_LOG.set(log)
    return log


class Outbound:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, verify=True):
        # trust_env=False: never route a local call through a proxy from the environment
        self._client = httpx.AsyncClient(
            transport=transport,
            verify=verify,
            timeout=httpx.Timeout(10.0, read=180.0),
            trust_env=False,
        )
        self._log: list[dict] = []

    def begin_turn(self) -> None:
        self._log = []

    def connections(self) -> list[dict]:
        return list(self._log)

    def note(self, url: str, reason: str) -> None:
        """Record a connection. Also used for calls a child process makes on NOVA's behalf."""
        if reason not in REASONS:
            raise ValueError(f"outbound reason {reason!r} is not registered in nova.net.REASONS")
        host = httpx.URL(url).host
        log = _OWN_LOG.get()
        log = self._log if log is None else log
        log.append({"host": host, "reason": reason, "loopback": is_loopback(host)})
        del log[:-200]  # a long-lived process (the runner) must not grow this forever

    async def request(self, method: str, url: str, *, reason: str, **kw) -> httpx.Response:
        self.note(url, reason)
        return await self._client.request(method, url, **kw)

    def stream(self, method: str, url: str, *, reason: str, **kw):
        self.note(url, reason)
        return self._client.stream(method, url, **kw)

    def forget_cookies(self) -> None:
        """Drop any cookie the shared client stored from a response (account calls send their own header)."""
        self._client.cookies.clear()

    async def aclose(self) -> None:
        await self._client.aclose()
