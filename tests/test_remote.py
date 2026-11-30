"""The LAN listener: HTTPS names, a login for everything, the local listener unchanged."""
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from nova import auth, tls
from nova.api import create_app
from nova.config import load_config
from nova.net import Outbound

from test_api import ApiShelf
from test_chat import FakeBrain

LAN = "https://192.0.2.42:4743"
LOCAL = "http://127.0.0.1:4700"
PASSWORD = "a long enough password"


@pytest.fixture
def remote_cfg(corpus_cfg):
    cfg = replace(corpus_cfg, remote_enabled=True, remote_port=4743)
    (cfg.ui_dist / "assets").mkdir(parents=True)
    (cfg.ui_dist / "index.html").write_text('<!doctype html><div id="root"></div>')
    auth.set_password(cfg, PASSWORD)
    return cfg


@pytest.fixture
def app(remote_cfg):
    return create_app(remote_cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound(), remote_names=["192.0.2.42"])


def lan(app):
    return TestClient(app, base_url=LAN, headers={"origin": LAN})


def sign_in(client, password=PASSWORD):
    return client.post("/api/auth/login", json={"password": password})


def test_config(tmp_path):
    cfg = load_config(tmp_path / "none.toml")
    assert (cfg.remote_enabled, cfg.remote_bind, cfg.remote_port, cfg.remote_session_days) == (False, "0.0.0.0", 4743, 30)
    f = tmp_path / "nova.toml"
    f.write_text('[remote]\nenabled = true\nport = 4800\nnames = ["nova.home"]\n')
    cfg = load_config(f)
    assert (cfg.remote_enabled, cfg.remote_port, cfg.remote_names) == (True, 4800, ("nova.home",))
    f.write_text('[remote]\nenabled = true\nport = 4700\n')
    with pytest.raises(ValueError):
        load_config(f)


def test_everything_on_the_lan_needs_a_login(app):
    with lan(app) as client:
        assert client.get("/api/runs").status_code == 401
        assert client.get("/api/memory/search?q=x", headers={"x-nova-token": "anything"}).status_code == 401
        page = client.get("/", follow_redirects=False)
        assert page.status_code == 302 and page.headers["location"] == "/login?next=/"
        assert client.get("/login").status_code == 200 and "NOVA" in client.get("/login").text
        assert client.get("/login.js").status_code == 200


def test_signing_in_and_out(app, remote_cfg):
    with lan(app) as client:
        assert sign_in(client, "wrong password!!").status_code == 401
        ok = sign_in(client)
        assert ok.status_code == 200
        cookie = ok.headers["set-cookie"].lower()
        assert "nova_session=" in cookie and "secure" in cookie and "httponly" in cookie and "samesite=strict" in cookie
        assert client.get("/api/runs").status_code == 200
        assert client.get("/api/auth/me").json() == {"remote": True, "signed_in": True}
        assert client.post("/api/auth/logout", json={}).status_code == 200
        assert client.get("/api/runs").status_code == 401


def test_five_wrong_passwords_lock_the_address(app):
    with lan(app) as client:
        for _ in range(5):
            assert sign_in(client, "wrong password!!").status_code == 401
        locked = sign_in(client)
        assert locked.status_code == 429 and "15 minutes" in locked.json()["error"]


def test_no_password_set_means_no_lan_login(remote_cfg):
    (remote_cfg.data_dir / "auth.json").unlink()
    app = create_app(remote_cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound(), remote_names=["192.0.2.42"])
    with lan(app) as client:
        refused = sign_in(client)
        assert refused.status_code == 503 and "nova password" in refused.json()["error"]


def test_lan_names_and_origins_are_checked(app):
    with TestClient(app, base_url="https://evil.example:4743") as client:
        assert client.get("/login").status_code == 403
    with TestClient(app, base_url=LAN, headers={"origin": "https://evil.example"}) as client:
        assert sign_in(client).status_code == 403


def test_the_local_listener_is_unchanged(app):
    with TestClient(app, base_url=LOCAL) as client:
        assert client.get("/api/runs").status_code == 200
        assert client.get("/api/auth/me").json() == {"remote": False, "signed_in": False}


def test_the_ca_certificate_can_be_downloaded(app, remote_cfg):
    tls.ensure(remote_cfg, ["192.0.2.42"])
    with lan(app) as client:
        ca = client.get("/nova-ca.pem")
        assert ca.status_code == 200 and b"BEGIN CERTIFICATE" in ca.content
        assert b"PRIVATE" not in ca.content


def test_a_bodyless_delete_works_once_signed_in(app):
    with lan(app) as client:
        assert client.delete("/api/uploads/u-missing").status_code == 401
        sign_in(client)
        assert client.delete("/api/uploads/u-missing").status_code in (200, 204, 404)


def test_the_password_command(tmp_path, monkeypatch, capsys):
    from nova import cli
    config = tmp_path / "nova.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path / "data"}"\n')
    monkeypatch.setenv("NOVA_CONFIG", str(config))
    answers = iter(["a long enough password", "a long enough password"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert cli.main(["password"]) == 0
    assert auth.check_password(load_config(config), "a long enough password")
    answers = iter(["another long password", "a different one!!"])
    assert cli.main(["password"]) == 1 and "differ" in capsys.readouterr().out
