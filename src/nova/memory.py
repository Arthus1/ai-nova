"""The one door for new knowledge: facts are stored in and deleted from NOVA's memory store (memstore)."""

from __future__ import annotations

from . import memstore
from .config import Config
from .index import Index
from .net import Outbound

TAGS = ["nova"]


class MemoryFailed(Exception):
    """A fact could not be stored or deleted. The message is the plain reason."""


async def remember(cfg: Config, outbound: Outbound, index: Index, text: str) -> dict:
    """Store `text` as a memory fact. Returns {"id", "node"}; raises MemoryFailed."""
    try:
        db = memstore.open_memory(cfg.memory_db)
        try:
            fact_id = memstore.store(db, text, TAGS, None, budget_chars=cfg.memory_budget_chars)
        finally:
            db.close()
    except memstore.BudgetExceeded as exc:
        raise MemoryFailed(str(exc)) from None
    return {"id": fact_id, "node": index.add_fact(fact_id, text, TAGS)}


async def forget(cfg: Config, outbound: Outbound, index: Index, fact_id: str) -> None:
    """Delete a fact from NOVA's memory, then drop its node."""
    db = memstore.open_memory(cfg.memory_db)
    try:
        memstore.delete(db, fact_id)
    finally:
        db.close()
    index.remove(f"fact:{fact_id}")
