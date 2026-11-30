import ssl
from pathlib import Path

import httpx

import nova.kitchenhttp as kh
from nova.api import create_app
from nova.config import load_config
from nova.net import Outbound


def test_kitchen_ssl_context_verifies():
    ctx = kh.kitchen_ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True


def test_bundled_intermediate_loads():
    pem = Path(kh.__file__).parent / "kitchen_certs" / "sectigo-public-server-authentication-ca-dv-r36.pem"
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(pem))
    subjects = [tuple(x for rdn in c["subject"] for x in rdn) for c in ctx.get_ca_certs()]
    assert any(("commonName", "Sectigo Public Server Authentication CA DV R36") in s for s in subjects)


def test_kitchen_uses_verify_client_by_default(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr("nova.api.kitchen_ssl_context", lambda: seen.append(1) or ssl.create_default_context())
    p = tmp_path / "nova.toml"
    p.write_text(f'data_dir="{tmp_path}"\n')
    app = create_app(load_config(p))
    assert seen
    assert app.state.kitchen_outbound is not None


def test_injected_outbound_is_respected(tmp_path):
    p = tmp_path / "nova.toml"
    p.write_text(f'data_dir="{tmp_path}"\n')
    ob = Outbound(httpx.MockTransport(lambda r: httpx.Response(200)))
    app = create_app(load_config(p), outbound=ob)
    assert app.state.kitchen_outbound is ob
