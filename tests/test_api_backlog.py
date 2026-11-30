from dataclasses import replace
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from nova import backlog
from nova.api import create_app
from nova.net import Outbound

from test_api import ApiShelf
from test_chat import FakeBrain

FILE = "# Backlog\n- [ ] one\n- [ ] two <!-- cat:Home -->\n  a note\n"


@pytest.fixture
def setup(corpus_cfg, tmp_path):
    (corpus_cfg.vault_dir / "Backlog.md").write_text(FILE)
    app = create_app(corpus_cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound())
    with TestClient(app, base_url="http://127.0.0.1:4700") as client:
        yield client, corpus_cfg.vault_dir


def test_list(setup):
    client, _ = setup
    data = client.get("/api/backlog").json()
    assert [(i["text"], i["category"], i["notes"]) for i in data["items"]] == [
        ("one", "Other", None), ("two", "Home", "a note")]
    assert data["categories"] == ["Work", "Home", "Other"] and data["default"] == "Other"
    assert data["version"] != "missing"


def test_writes_answer_the_fresh_list_and_need_the_version(setup):
    client, vault = setup
    version = client.get("/api/backlog").json()["version"]
    added = client.post("/api/backlog", json={"text": "three", "category": "Work", "notes": "", "version": version})
    assert added.status_code == 200 and [i["text"] for i in added.json()["items"]] == ["one", "two", "three"]
    assert "- [ ] three <!-- cat:Work -->" in (vault / "Backlog.md").read_text()
    stale = client.patch("/api/backlog", json={"index": 1, "done": True, "version": version})
    assert stale.status_code == 409 and "changed in Obsidian" in stale.json()["error"]
    fresh = added.json()["version"]
    ticked = client.patch("/api/backlog", json={"index": 1, "done": True, "version": fresh}).json()
    assert ticked["items"][0]["done"] is True
    moved = client.post("/api/backlog/move", json={"index": 1, "direction": "down", "version": ticked["version"]}).json()
    assert [i["text"] for i in moved["items"]] == ["two", "one", "three"]
    gone = client.request("DELETE", "/api/backlog", json={"index": moved["items"][0]["index"],
                                                         "version": moved["version"]}).json()
    assert [i["text"] for i in gone["items"]] == ["one", "three"]
    assert client.patch("/api/backlog", json={"index": 1, "done": True}).status_code == 400  # no version


def test_bad_requests(setup):
    client, _ = setup
    version = client.get("/api/backlog").json()["version"]
    assert client.post("/api/backlog/move", json={"index": 1, "direction": "up", "version": version}).status_code == 400
    assert client.patch("/api/backlog", json={"index": 0, "done": True, "version": version}).status_code == 400
    assert client.post("/api/backlog", json={"text": " ", "version": version}).status_code == 400


def test_categories(setup):
    client, vault = setup
    added = client.post("/api/backlog/categories", json={"name": "RH403"}).json()
    assert added["categories"][-1] == "RH403"
    assert "- RH403" in (vault / "Backlog-Config.md").read_text()
    in_use = client.request("DELETE", "/api/backlog/categories", json={"name": "Home"})
    assert in_use.status_code == 400 and "1 backlog item uses it" in in_use.json()["error"]
    assert client.request("DELETE", "/api/backlog/categories", json={"name": "RH403"}).json()["categories"] == [
        "Work", "Home", "Other"]


def test_add_to_today(setup, monkeypatch):
    client, vault = setup
    monkeypatch.setattr(backlog, "now", lambda: datetime(2026, 11, 18, 9, 30))
    first = client.post("/api/backlog/today", json={"index": 2}).json()
    assert first == {"note": "Daily Notes/November 18th, 2026.md", "skipped": False}
    note = (vault / "Daily Notes" / "November 18th, 2026.md").read_text()
    assert "# Daily Goals\n\n- [ ] two\n  a note\n\n# Summary" in note
    assert client.post("/api/backlog/today", json={"index": 2}).json()["skipped"] is True


def test_a_missing_backlog_is_an_empty_list_and_no_vault_is_404(corpus_cfg):
    app = create_app(corpus_cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound())
    with TestClient(app, base_url="http://127.0.0.1:4700") as client:
        data = client.get("/api/backlog").json()
        assert data["items"] == [] and data["version"] == "missing"
        first = client.post("/api/backlog", json={"text": "first", "version": "missing"}).json()
        assert [i["text"] for i in first["items"]] == ["first"]
    app = create_app(replace(corpus_cfg, vault_dir=None), shelf=ApiShelf(FakeBrain()), outbound=Outbound())
    with TestClient(app, base_url="http://127.0.0.1:4700") as client:
        assert client.get("/api/backlog").status_code == 404
