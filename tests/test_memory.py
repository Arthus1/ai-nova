"""`remember` and `forget`: facts go into NOVA's memory store and the index shows them at once."""
from dataclasses import replace

import pytest

from nova import memstore
from nova.index import Index
from nova.memory import MemoryFailed, forget, remember
from nova.net import Outbound
from nova.store import open_db


@pytest.fixture
def env(cfg):
    index = Index(open_db(cfg.db_path), cfg)
    index.refresh()
    return cfg, index


def stored(cfg) -> list[dict]:
    db = memstore.open_memory(cfg.memory_db)
    try:
        return [dict(r) for r in db.execute("SELECT id, content, tags FROM memory_conclusions")]
    finally:
        db.close()


async def test_remember_stores_in_memory_and_adds_the_node_at_once(env):
    cfg, index = env
    out = Outbound()
    result = await remember(cfg, out, index, "The finish window is 900 ms")
    fact = next(f for f in stored(cfg) if f["id"] == result["id"])
    assert fact["content"] == "The finish window is 900 ms" and "nova" in fact["tags"]
    assert result["node"]["id"] == f"fact:{result['id']}"
    assert {"source": f"fact:{result['id']}", "target": "hub:fact"} in result["node"]["links"]
    assert index.search("finish window")[0].node_id == f"fact:{result['id']}"
    assert out.connections() == []  # nothing leaves the machine


async def test_a_full_budget_is_a_plain_failure(env):
    cfg, index = env
    with pytest.raises(MemoryFailed):
        await remember(replace(cfg, memory_budget_chars=1), Outbound(), index, "x" * 50)


async def test_forget_deletes_the_fact_and_removes_its_node(env):
    cfg, index = env
    made = await remember(cfg, Outbound(), index, "A fact to forget")
    await forget(cfg, Outbound(), index, made["id"])
    assert made["id"] not in {f["id"] for f in stored(cfg)}
    assert index.node(f"fact:{made['id']}") is None
