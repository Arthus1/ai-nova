from nova import memstore, runs
from nova.overview import overview
from nova.store import open_db

def test_overview_counts_nova_runs(cfg):
    db = open_db(cfg.db_path)
    a = runs.create_run(db, prompt="tidy", skill="graft")
    runs.update_run(db, a.id, status="finished", started_at="2026-11-17T08:00:00.000000Z",
                    finished_at="2026-11-17T08:02:00.000000Z", cost_usd=0.0, session_id="ns1")
    db.execute("INSERT INTO conversations(id, title, created_at, updated_at) VALUES ('c', 't', '2026', '2026')")
    db.execute("INSERT INTO turns(conversation_id, route, question, answer, timings, model, status, created_at) "
               "VALUES ('c','chat','q','a','{\"first_token_ms\": 1000}','qwen3.5:9b','ok', datetime('now'))")
    db.execute("INSERT INTO turns(conversation_id, route, question, answer, timings, model, status, created_at) "
               "VALUES ('c','chat','q','a','{\"first_token_ms\": 3000}','claude-haiku-5-5','ok', datetime('now'))")
    db.commit()
    o = overview(cfg, db, now_iso="2026-11-17T12:00:00Z")
    assert o["sources"] == {"nova": True}
    t = o["tiles"]
    assert (t["total_runs"], t["active"], t["finished"], t["errors"]) == (1, 0, 1, 0)
    assert t["compute_s"] == 120 and t["avg_duration_s"] == 120
    assert o["daily"][-1] == {"day": "2026-11-17", "nova": 1}
    assert {r["where"] for r in o["recent"]} == {"nova"}
    assert o["top_skills"][0]["skill"] == "graft"
    assert o["chat"] == {"answers": 2, "median_first_word_ms": 2000, "local": 1, "cloud": 1}
    assert o["memory"]["facts"] == 2   # the cfg fixture's memory: f1 and f4 (consolidated and user_model are not counted)
    assert o["session_sources"] == {"ns1": "nova"}


def test_overview_memory(cfg, tmp_path):
    from dataclasses import replace
    cfg = replace(cfg, data_dir=tmp_path / "empty-data")
    mem = memstore.open_memory(cfg.memory_db)
    memstore.store(mem, "x" * 10, [], None, budget_chars=1000)
    o = overview(cfg, open_db(cfg.db_path), now_iso="2026-11-17T12:00:00Z")
    assert o["memory"]["facts"] == 1 and o["memory"]["budget_used"] == 10


