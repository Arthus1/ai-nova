"""[chat] scope is the saved default. The page can keep another choice for one visit."""
from dataclasses import replace

from fastapi.testclient import TestClient

from nova.api import create_app
from nova.config import load_config, write_chat_scope
from nova.net import Outbound

from test_api import ApiShelf, parse_sse
from test_chat import FakeBrain


def test_chat_scope_defaults_to_brain(tmp_path):
    assert load_config(tmp_path / "missing.toml").chat_scope == "brain"


def test_chat_scope_reads_vault(tmp_path):
    path = tmp_path / "nova.toml"
    path.write_text('[chat]\nscope = "vault"\n')
    cfg = load_config(path)
    assert cfg.chat_scope == "vault"
    assert cfg.config_path == path


def test_chat_scope_rejects_a_bad_value(tmp_path):
    path = tmp_path / "nova.toml"
    path.write_text('[chat]\nscope = "everything"\n')
    try:
        load_config(path)
    except ValueError as exc:
        assert "chat.scope" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_write_chat_scope_updates_only_the_chat_table(tmp_path):
    path = tmp_path / "nova.toml"
    path.write_text(
        '[vault]\ndir = "/tmp/notes"\n\n'
        '[chat]\nprompt_budget = 2500\n\n'
        '[[known_question]]\nask = "where is the hose"\nscope = "brain"\n'
    )
    write_chat_scope(path, "vault")
    text = path.read_text()
    assert 'dir = "/tmp/notes"' in text
    assert 'prompt_budget = 2500' in text
    assert 'ask = "where is the hose"' in text
    assert 'scope = "brain"' in text
    assert '[chat]' in text
    assert text.count('scope = "vault"') == 1
    assert load_config(path).chat_scope == "vault"


def test_write_chat_scope_appends_a_chat_table(tmp_path):
    path = tmp_path / "nova.toml"
    path.write_text('[vault]\ninclude = ["AI Brain"]\n')
    write_chat_scope(path, "vault")
    assert load_config(path).chat_scope == "vault"
    assert 'include = ["AI Brain"]' in path.read_text()


def test_saving_vault_scope_indexes_the_rest_of_the_vault(cfg):
    path = cfg.data_dir / "nova.toml"
    path.write_text('[vault]\ninclude = ["AI Brain"]\n\n[chat]\nscope = "brain"\n')
    app = create_app(replace(cfg, config_path=path, chat_scope="brain"), shelf=ApiShelf(FakeBrain()), outbound=Outbound())
    with TestClient(app, base_url="http://127.0.0.1:4700") as client:
        assert client.get("/api/graph").json()["vault"]["notes"] == 0
        saved = client.post("/api/chat/scope", json={"scope": "vault"})
        assert saved.status_code == 200
        text = path.read_text()
        assert 'include = ["AI Brain"]' in text
        assert "whole = true" in text
        assert load_config(path).vault_whole is True
        assert client.get("/api/graph").json()["vault"]["notes"] >= 1


def test_saving_chat_scope_writes_the_file_and_is_the_default(cfg):
    path = cfg.data_dir / "nova.toml"
    path.write_text('[vault]\ndir = "/tmp/notes"\n\n[[known_question]]\nask = "x"\nscope = "brain"\n')
    app = create_app(replace(cfg, config_path=path, chat_scope="brain"), shelf=ApiShelf(FakeBrain()), outbound=Outbound())
    with TestClient(app, base_url="http://127.0.0.1:4700") as client:
        assert client.get("/api/chat/scope").json() == {"scope": "brain"}
        saved = client.post("/api/chat/scope", json={"scope": "vault"})
        assert saved.status_code == 200
        assert saved.json() == {"scope": "vault"}
        assert client.get("/api/chat/scope").json() == {"scope": "vault"}
        text = path.read_text()
        assert 'scope = "vault"' in text
        assert 'scope = "brain"' in text
        assert 'dir = "/tmp/notes"' in text
        assert client.post("/api/chat/scope", json={"scope": "everywhere"}).status_code == 400
        body = client.post("/api/chat", json={"text": "alpha web app"}).text
        sources = next(data for name, data in parse_sse(body) if name == "sources")
        assert sources["scope"] == "vault"
        chosen = client.post("/api/chat", json={"text": "alpha web app", "scope": "brain"}).text
        override = next(data for name, data in parse_sse(chosen) if name == "sources")
        assert override["scope"] == "brain"
        assert load_config(path).chat_scope == "vault"
