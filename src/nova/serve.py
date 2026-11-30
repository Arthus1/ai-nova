"""`nova serve`: loopback HTTP for this machine and, when [remote] is on, HTTPS for the LAN, one process."""

from __future__ import annotations

import asyncio
import contextlib
import signal

import uvicorn

from .config import Config
from .tls import TlsFiles


class _Server(uvicorn.Server):
    """A uvicorn server that leaves signals to NOVA: two servers' own handlers would replace each other."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


async def serve_both(app, cfg: Config, files: TlsFiles, stop: asyncio.Event | None = None) -> None:
    local = _Server(uvicorn.Config(app, host=cfg.host, port=cfg.port, log_level="info"))
    lan = _Server(uvicorn.Config(app, host=cfg.remote_bind, port=cfg.remote_port, log_level="info",
                                 ssl_certfile=str(files.cert), ssl_keyfile=str(files.key),
                                 lifespan="off"))  # the app starts and stops once, with the local server
    stop = stop or asyncio.Event()
    loop = asyncio.get_running_loop()

    def on_signal() -> None:
        if stop.is_set():  # a second signal: stop now
            local.force_exit = lan.force_exit = True
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(sig, on_signal)

    async def stopper() -> None:
        await stop.wait()
        local.should_exit = lan.should_exit = True

    watcher = asyncio.create_task(stopper())
    try:
        # the LAN listener is optional: if it cannot start (port taken), this machine keeps NOVA
        await asyncio.gather(local.serve(), lan.serve())
    finally:
        watcher.cancel()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                loop.remove_signal_handler(sig)
