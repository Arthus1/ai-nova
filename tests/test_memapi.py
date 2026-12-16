import json


import httpx
import pytest
from fastapi.testclient import TestClient

from nova import memstore
from nova.api import create_app
from nova.index import Index
from nova.memory import forget, remember
from nova.memapi import TOOLS
from nova.net import Outbound
from nova.store import open_db

from test_api import ApiShelf
from test_chat import FakeBrain

BASE = "http://127.0.0.1:4700"
TOKEN = "tok-123"


@pytest.fixture
def env(cfg, tmp_path):
    from dataclasses import replace
    cfg = replace(cfg, data_dir=tmp_path / "empty-data")  # a memory.db with no facts yet
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.token_path.write_text(TOKEN)
    cfg.ui_dist.mkdir(parents=True)
    (cfg.ui_dist / "index.html").write_text("<div id=\"root\"></div>")
    app = create_app(cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound())
    with TestClient(app, base_url=BASE) as client:
        yield client, cfg


H = {"X-Nova-Token": TOKEN}


def rpc(client, method, params=None, msg_id=1):
    body = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/api/memory/mcp", json=body, headers=H)


def call(client, tool, args=None):
    return rpc(client, "tools/call", {"name": tool, "arguments": args or {}}).json()


ROUTES = [("get", "/api/memory/search?q=x"), ("post", "/api/memory/store"),
          ("get", "/api/memory/user-model"), ("post", "/api/memory/mcp")]


@pytest.mark.parametrize("method,path", ROUTES)
def test_token_required(env, method, path):
    client, cfg = env
    assert getattr(client, method)(path, **({"json": {}} if method == "post" else {})).status_code == 401


def test_token_as_query_parameter(env):
    client, cfg = env
    assert client.get(f"/api/memory/user-model?token={TOKEN}").status_code == 200


def test_store_201_and_409(env):
    client, cfg = env
    r = client.post("/api/memory/store", json={"content": " a fact ", "tags": ["tool", 3], "session_id": "s1"},
                    headers=H)
    assert r.status_code == 201
    db = memstore.open_memory(cfg.memory_db)
    row = db.execute("SELECT content, tags, session_id FROM memory_conclusions WHERE id = ?",
                     (r.json()["id"],)).fetchone()
    assert (row["content"], json.loads(row["tags"])) == ("a fact", ["tool"]) and row["session_id"]
    assert client.post("/api/memory/store", json={"content": "  "}, headers=H).json() == {"error": "content is required"}
    assert client.post("/api/memory/store", json=[1], headers=H).json() == {"error": "Invalid body"}
    memstore.store(db, "x" * (cfg.memory_budget_chars - 10), [], None, budget_chars=cfg.memory_budget_chars)
    full = client.post("/api/memory/store", json={"content": "too much"}, headers=H)
    assert full.status_code == 409 and full.json()["error"].startswith("Memory at ")


def test_search_requires_q_and_answers_results(env):
    client, cfg = env
    assert client.get("/api/memory/search", headers=H).json() == {"error": "q is required"}
    client.post("/api/memory/store", json={"content": "graft maps code"}, headers=H)
    results = client.get("/api/memory/search?q=graft&limit=nope", headers=H).json()["results"]
    assert results[0]["content"] == "graft maps code" and set(results[0]) == {
        "id", "content", "content_type", "source_id", "rank"}


def test_user_model(env):
    client, cfg = env
    assert client.get("/api/memory/user-model", headers=H).json() == {"user_model": "No memory yet."}


def test_mcp_initialize(env):
    client, cfg = env
    r = rpc(client, "initialize", {})
    assert r.json()["result"]["serverInfo"] == {"name": "nova-memory", "version": "1.0.0"}
    assert r.json()["result"]["protocolVersion"] == "2024-11-05" and r.headers["mcp-session-id"]


def test_mcp_tools_list(env):
    client, cfg = env
    assert [t["name"] for t in rpc(client, "tools/list").json()["result"]["tools"]] == [
        "memory_store", "memory_search", "memory_get_user_model", "memory_batch", "memory_delete"]


def text(answer):
    return answer["result"]["content"][0]["text"]


def test_mcp_store_search_delete_texts(env):
    client, cfg = env
    stored = text(call(client, "memory_store", {"content": "opencode reports tools late", "tags": ["tool"]}))
    assert stored.startswith("Stored with id: ")
    fid = stored.removeprefix("Stored with id: ")
    found = json.loads(text(call(client, "memory_search", {"query": "opencode tools", "limit": 500})))
    assert found[0]["id"] == fid
    assert text(call(client, "memory_get_user_model")) == "- opencode reports tools late"
    assert text(call(client, "memory_delete", {"id": fid})) == f"Deleted: {fid}"
    assert text(call(client, "memory_delete", {"id": fid})) == f"Not found: {fid}"


def test_mcp_batch_budget_line(env):
    client, cfg = env
    lines = text(call(client, "memory_batch", {"operations": [{"action": "store", "content": "abc"}]})).split("\n")
    assert lines[0].startswith("stored: ") and lines[-1] == f"Budget: 3/{cfg.memory_budget_chars} chars ({cfg.memory_budget_chars - 3} remaining)"


def test_mcp_errors(env):
    client, cfg = env
    assert call(client, "memory_store", {"content": ""})["error"] == {"code": -32602, "message": "content is required"}
    assert call(client, "memory_delete", {})["error"]["message"] == "id is required"
    assert call(client, "nope")["error"] == {"code": -32602, "message": "Unknown tool: nope"}
    assert rpc(client, "resources/list").json()["error"] == {"code": -32601, "message": "Method not found: resources/list"}
    assert client.post("/api/memory/mcp", content=b"{x", headers={**H, "content-type": "application/json"}).json() == {"error": "Invalid JSON"}


def test_mcp_notification_202(env):
    client, cfg = env
    r = client.post("/api/memory/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=H)
    assert r.status_code == 202 and r.content == b""


# -- NOVA's own memory use in nova mode ---------------------------------------------

async def test_remember_native_in_nova_mode(cfg):
    index = Index(open_db(cfg.db_path), cfg)
    index.refresh()

    def no_http(request):
        raise AssertionError("no HTTP call expected")

    out = Outbound(httpx.MockTransport(no_http))
    result = await remember(cfg, out, index, "The runner lock lives in the data dir")
    db = memstore.open_memory(cfg.memory_db)
    assert db.execute("SELECT content FROM memory_conclusions WHERE id = ?", (result["id"],)).fetchone()[0] == \
        "The runner lock lives in the data dir"
    assert index.node(f"fact:{result['id']}") is not None and out.connections() == []
    await forget(cfg, out, index, result["id"])
    assert memstore.search(db, "runner lock") == [] and index.node(f"fact:{result['id']}") is None


def test_index_reads_memory_db(cfg):
    db = memstore.open_memory(cfg.memory_db)
    memstore.store(db, "only in nova memory", ["learning"], None, fact_id="n1", budget_chars=1000)
    index = Index(open_db(cfg.db_path), cfg)
    index.refresh()
    assert index.node("fact:n1")["excerpt"] == "only in nova memory"


def test_a_fresh_machine_gets_its_token_once_and_private(tmp_path):
    import stat
    from dataclasses import replace
    from nova.config import Config
    from nova.memapi import ensure_token
    cfg = replace(Config(), data_dir=tmp_path / "fresh")
    ensure_token(cfg)
    first = cfg.token_path.read_text()
    assert len(first.strip()) >= 32 and stat.S_IMODE(cfg.token_path.stat().st_mode) == 0o600
    ensure_token(cfg)
    assert cfg.token_path.read_text() == first  # never replaced


def test_the_token_header_file_follows_the_token_and_is_private(tmp_path):
    import stat
    from dataclasses import replace
    from nova.config import Config
    from nova.memapi import ensure_token
    cfg = replace(Config(), data_dir=tmp_path / "fresh")
    ensure_token(cfg)
    header = cfg.token_header_path
    assert header.read_text() == f"X-Nova-Token: {cfg.token_path.read_text().strip()}\n"
    assert stat.S_IMODE(header.stat().st_mode) == 0o600
    cfg.token_path.write_text("another-token\n")  # the owner replaced the token
    header.chmod(0o644)
    ensure_token(cfg)
    assert header.read_text() == "X-Nova-Token: another-token\n" and stat.S_IMODE(header.stat().st_mode) == 0o600
    assert cfg.token_path.read_text() == "another-token\n"
