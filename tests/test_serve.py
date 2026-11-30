"""Both listeners in one process, on real sockets: plain HTTP on loopback, HTTPS with a login on the LAN."""
import asyncio
import socket
import ssl
from dataclasses import replace

import httpx

from nova import auth, serve, tls
from nova.api import create_app
from nova.net import Outbound

from test_api import ApiShelf
from test_chat import FakeBrain


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_both_listeners_answer_and_stop_together(corpus_cfg):
    local_port, lan_port = free_port(), free_port()
    cfg = replace(corpus_cfg, port=local_port, remote_enabled=True, remote_port=lan_port, remote_bind="127.0.0.1")
    auth.set_password(cfg, "a long enough password")
    names = ["127.0.0.1"]
    files = tls.ensure(cfg, names)
    app = create_app(cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound(), remote_names=names)
    stop = asyncio.Event()
    task = asyncio.create_task(serve.serve_both(app, cfg, files, stop=stop))
    trusted = ssl.create_default_context(cafile=str(files.ca))
    try:
        async with httpx.AsyncClient(verify=trusted) as client:
            for _ in range(100):
                try:
                    local = await client.get(f"http://127.0.0.1:{local_port}/api/health")
                    lan = await client.get(f"https://127.0.0.1:{lan_port}/api/runs")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.05)
            assert local.status_code == 200
            assert lan.status_code == 401  # TLS verified against NOVA's CA, and a login is required
            login = await client.post(f"https://127.0.0.1:{lan_port}/api/auth/login",
                                      json={"password": "a long enough password"},
                                      headers={"origin": f"https://127.0.0.1:{lan_port}"})
            assert login.status_code == 200
            assert (await client.get(f"https://127.0.0.1:{lan_port}/api/runs")).status_code == 200
        async with httpx.AsyncClient() as plain:  # nothing on the LAN port speaks plain HTTP
            try:
                answer = await plain.get(f"http://127.0.0.1:{lan_port}/api/health")
                assert answer.status_code >= 400
            except httpx.HTTPError:
                pass
    finally:
        stop.set()
        await asyncio.wait_for(task, 10)
