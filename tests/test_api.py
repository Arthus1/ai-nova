import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from nova.api import create_app
from nova.net import Outbound

from test_chat import FakeBrain, FakeShelf

BASE = "http://127.0.0.1:4700"


OPTIONS = [
    {"id": "ollama:fake:1", "provider": "ollama", "model": "fake:1", "where": "local"},
    {"id": "claude:haiku", "provider": "claude", "model": "haiku", "where": "cloud"},
]


class ApiShelf(FakeShelf):
    live = "ollama:fake:1"

    async def describe(self):
        current = next(o for o in OPTIONS if o["id"] == self.live)
        return {"live": self.live, "provider": current["provider"], "model": current["model"],
                "where": current["where"], "reachable": True, "present": True, "loaded": False,
                "options": OPTIONS}

    async def switch(self, brain_id):
        if brain_id not in [o["id"] for o in OPTIONS]:
            raise KeyError(brain_id)
        self.live = brain_id


def parse_sse(body: str) -> list[tuple[str, dict]]:
    events = []
    for block in body.strip().split("\n\n"):
        lines = block.split("\n")
        assert lines[0].startswith("event: ") and lines[1].startswith("data: ")
        events.append((lines[0][7:], json.loads(lines[1][6:])))
    return events


@pytest.fixture
def app_parts(corpus_cfg):
    dist = corpus_cfg.ui_dist
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>NOVA</title>")
    (dist / "assets" / "app.js").write_text("console.log('nova')")
    brain = FakeBrain()
    outbound = Outbound()
    app = create_app(corpus_cfg, shelf=ApiShelf(brain), outbound=outbound)
    return app, brain, outbound, corpus_cfg


@pytest.fixture
def client(app_parts):
    with TestClient(app_parts[0], base_url=BASE) as c:
        yield c


def chat(client, text, conversation_id=None):
    return client.post("/api/chat", json={"text": text, "conversation_id": conversation_id})


def test_health(client):
    assert client.get("/api/health").json() == {"ok": True, "version": "0.4.4"}


def test_graph_shape(client):
    graph = client.get("/api/graph").json()
    assert graph["counts"] == {"Notes": 12}
    assert set(graph["nodes"][0]) == {"id", "kind", "group", "title", "degree"}
    assert graph["links"] == []


def test_graph_refreshes_when_a_note_appears(client, app_parts):
    cfg = app_parts[3]
    assert client.get("/api/graph").json()["counts"] == {"Notes": 12}
    (cfg.vault_dir / "Notes" / "new-note.md").write_text("fresh")
    assert client.get("/api/graph").json()["counts"] == {"Notes": 13}


def test_node_and_404(client):
    node = client.get("/api/node", params={"id": "note:Notes/backup-drive.md"}).json()
    assert node["title"] == "backup-drive" and node["excerpt"].startswith("Backups go")
    assert client.get("/api/node", params={"id": "note:nope"}).status_code == 404


def test_refresh(client):
    report = client.post("/api/index/refresh", json={}).json()
    assert report["nodes"] == 12 and report["warnings"]  # the corpus has no memory database


def test_chat_sse_format(client):
    response = chat(client, "where do backups go?")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(response.text)
    assert [name for name, _ in events] == ["conversation", "route", "sources", "token", "token", "done"]
    assert events[2][1]["ids"][0] == "note:Notes/backup-drive.md"


@pytest.mark.parametrize("body", [{"text": "   "}, {"text": ""}, {}, {"text": 5}, {"text": "x" * 4001}])
def test_chat_rejects_blank_and_oversized(client, body):
    response = client.post("/api/chat", json=body)
    assert response.status_code == 400 and "error" in response.json()


def test_chat_accepts_4000_characters(client):
    assert chat(client, "x" * 4000).status_code == 200


def test_chat_rejects_invalid_json(client):
    response = client.post("/api/chat", content=b"{nope", headers={"content-type": "application/json"})
    assert response.status_code == 400


def test_post_requires_json_content_type(client):
    response = client.post("/api/chat", content=b'{"text":"remember that junk"}',
                           headers={"content-type": "text/plain"})
    assert response.status_code == 415


def test_cross_origin_post_403(client):
    response = client.post("/api/chat", json={"text": "remember that junk"},
                           headers={"origin": "https://evil.example"})
    assert response.status_code == 403


def test_same_origin_post_allowed(client):
    assert client.post("/api/chat", json={"text": "good morning"},
                       headers={"origin": BASE}).status_code == 200


def test_chat_begins_turn(client, app_parts):
    outbound = app_parts[2]
    outbound._log.append({"host": "example.com", "reason": "brain.chat", "loopback": False})
    chat(client, "good morning")
    assert client.get("/api/drill/connections").json() == []


def test_brain_get_switch_unknown(client):
    info = client.get("/api/brain").json()
    assert info["model"] == "fake:1" and info["where"] == "local" and len(info["options"]) == 2
    switched = client.post("/api/brain", json={"id": "claude:haiku"}).json()
    assert switched["live"] == "claude:haiku" and switched["where"] == "cloud"
    assert client.get("/api/brain").json()["live"] == "claude:haiku"
    assert client.post("/api/brain", json={"id": "claude:nope"}).status_code == 404
    assert client.post("/api/brain", json={}).status_code == 404


def test_conversations_roundtrip(client):
    conv = parse_sse(chat(client, "where do backups go?").text)[0][1]["id"]
    chat(client, "good morning", conv)
    listing = client.get("/api/conversations").json()
    assert listing[0]["id"] == conv and listing[0]["turns"] == 2
    assert listing[0]["title"] == "where do backups go?"
    detail = client.get(f"/api/conversations/{conv}").json()
    first = detail["turns"][0]
    assert first["question"] == "where do backups go?" and first["answer"] == "An answer."
    assert first["sources"][0]["id"] == "note:Notes/backup-drive.md"
    assert first["sources"][0]["title"] == "backup-drive"
    assert first["sources"][0]["open_url"] == "obsidian://open?vault=corpus&file=Notes%2Fbackup-drive.md"
    assert first["status"] == "ok" and first["timings"]["prompt_tokens"] == 47
    assert client.get("/api/conversations/nope").status_code == 404


def test_headers(client):
    for path in ("/api/health", "/"):
        headers = client.get(path).headers
        assert headers["content-security-policy"].startswith("default-src 'self'")
        assert "connect-src 'self'" in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"


def test_bad_host_403(app_parts):
    with TestClient(app_parts[0], base_url="http://evil.example") as c:
        assert c.get("/api/health").status_code == 403
    with TestClient(app_parts[0], base_url="http://localhost:4700") as c:
        assert c.get("/api/health").status_code == 200


def test_static_files_and_spa_fallback(client):
    assert "NOVA" in client.get("/").text
    assert client.get("/assets/app.js").text == "console.log('nova')"
    assert "NOVA" in client.get("/conversation").text
    assert client.get("/api/nope").status_code == 404


@pytest.mark.parametrize("path", ["/nova.toml", "/nova.db", "/.env", "/config/nova.example.toml",
                                  "/../pyproject.toml", "/%2e%2e/pyproject.toml",
                                  "/assets/../../pyproject.toml", "/assets/%2e%2e/%2e%2e/pyproject.toml"])
def test_files_outside_dist_not_served(client, app_parts, path):
    cfg = app_parts[3]
    (cfg.ui_dist.parent / "pyproject.toml").write_text("SECRET-MARKER")
    (cfg.ui_dist.parent / "nova.toml").write_text("SECRET-MARKER")
    response = client.get(path)
    assert "SECRET-MARKER" not in response.text
    assert response.status_code in (200, 404)


def test_ui_not_built_503(corpus_cfg):
    app = create_app(corpus_cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound())
    with TestClient(app, base_url=BASE) as c:
        response = c.get("/")
        assert response.status_code == 503 and "npm --prefix ui run build" in response.text
        assert c.get("/api/health").status_code == 200


def test_overview_routes(client, app_parts, tmp_path, monkeypatch):
    numbers = client.get("/api/overview").json()
    assert {"tiles", "daily", "recent", "top_skills", "chat", "memory", "sources"} <= set(numbers)
    spend = client.get("/api/overview/usage").json()
    assert set(spend["periods"]) == {"today", "week", "month"} and len(spend["daily"]) == 14


def conv_of(response):
    return parse_sse(response.text)[0][1]["id"]


def test_preflight_marks_its_own_conversations(client):
    mine = conv_of(chat(client, "where do backups go?"))
    check = conv_of(client.post("/api/chat", json={"text": "good morning", "source": "check"}))
    sources = {c["id"]: c["source"] for c in client.get("/api/conversations").json()}
    assert sources == {mine: "you", check: "check"}
    assert client.post("/api/chat", json={"text": "hi", "source": "schedule"}).status_code == 400


def test_cleaning_up_conversations(client, app_parts):
    app = app_parts[0]
    mine = conv_of(chat(client, "where do backups go?"))
    checks = [conv_of(client.post("/api/chat", json={"text": "good morning", "source": "check"})) for _ in range(2)]
    other = conv_of(chat(client, "what is NOVA?"))
    db = app.state.deps.db
    db.execute("INSERT INTO runs(id, prompt, conversation_id, queued_at) VALUES ('r-0000aa', 'x', ?, 'x')", (mine,))
    db.commit()

    dry = client.post("/api/conversations/delete", json={"scope": "automated", "dry_run": True}).json()
    assert dry == {"deleted": 0, "would_delete": 2, "kept": [], "ids": []}
    assert len(client.get("/api/conversations").json()) == 4  # a dry run deletes nothing
    done = client.post("/api/conversations/delete", json={"scope": "automated"}).json()
    assert done["deleted"] == 2 and sorted(done["ids"]) == sorted(checks)
    assert {c["id"] for c in client.get("/api/conversations").json()} == {mine, other}
    assert db.execute("SELECT count(*) FROM turns WHERE conversation_id IN (?, ?)", checks).fetchone()[0] == 0

    app.state.deps.pending[mine] = SimpleNamespace(created=time.time() - 600)  # expired: waits no more
    app.state.deps.pending[other] = SimpleNamespace(created=time.time())  # a question waiting for a yes there
    picked = client.post("/api/conversations/delete", json={"ids": [mine, other, "nope"]}).json()
    assert picked["ids"] == [mine] and picked["kept"] == [{"id": other, "why": "it is waiting for your yes"}]
    # the run started from it stays, without the link
    assert db.execute("SELECT conversation_id FROM runs WHERE id = 'r-0000aa'").fetchone()[0] is None
    assert client.get(f"/api/conversations/{mine}").status_code == 404
    app.state.deps.pending.pop(mine)  # (a stand-in, not a real question)
    # a deleted conversation's id starts a new conversation next time
    assert conv_of(chat(client, "again", mine)) != mine

    app.state.deps.pending.clear()
    assert client.post("/api/conversations/delete", json={"scope": "all"}).json()["deleted"] == 2
    for bad in ({}, {"scope": "some"}, {"ids": []}, {"ids": [1]}, {"ids": "c1"}):
        assert client.post("/api/conversations/delete", json=bad).status_code == 400
