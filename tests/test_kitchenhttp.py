import asyncio

import httpx
import pytest

from nova.config import Config, load_config
from nova.kitchenhttp import TTL, KitchenCache, KitchenError, Pacer, json_or_error, raise_for_upstream
from nova.net import REASONS
from nova.store import open_db

from kitchen_fakes import FakeTecpal, fake_outbound


def test_config_reads_kitchen_section(tmp_path):
    p = tmp_path / "nova.toml"
    p.write_text('[kitchen]\nlanguage="de-DE"\ndevice="MC3.0"\nenabled=false\n')
    cfg = load_config(p)
    assert (cfg.kitchen_enabled, cfg.kitchen_language, cfg.kitchen_device) == (False, "de-DE", "MC3.0")
    p.write_text("")
    cfg = load_config(p)
    assert (cfg.kitchen_enabled, cfg.kitchen_language, cfg.kitchen_device) == (True, "pl-PL", "MC3.0")
    assert cfg.kitchen_dir == cfg.data_dir / "kitchen"


def test_reasons_registered():
    assert "kitchen.public" in REASONS and "kitchen.account" in REASONS


def test_schema_v8_tables(tmp_path):
    db = open_db(tmp_path / "n.db")
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"kitchen_cache", "kitchen_plan", "kitchen_shopping"} <= names
    assert db.execute("PRAGMA user_version").fetchone()[0] == 13


class FakeTime:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    async def sleep(self, s):
        self.sleeps.append(s)
        self.now += s
        await asyncio.sleep(0)


def pacer(t, **kw):
    return Pacer(clock=t.clock, sleep=t.sleep, **kw)


async def test_pacer_spaces_reads():
    t = FakeTime()
    p = pacer(t)
    async with p.slot(False):
        pass
    async with p.slot(False):
        pass
    assert t.sleeps == [1.0]


async def test_pacer_spaces_writes():
    t = FakeTime()
    p = pacer(t)
    async with p.slot(True):
        pass
    async with p.slot(True):
        pass
    assert t.sleeps == [3.0]


async def test_pacer_busy_beyond_max_wait():
    t = FakeTime()
    t.sleep = lambda s: asyncio.sleep(0)  # time stands still: all 12 queue up at once
    p = pacer(t)

    async def one():
        async with p.slot(False):
            pass

    results = await asyncio.gather(*[one() for _ in range(12)], return_exceptions=True)
    busy = [r for r in results if isinstance(r, KitchenError)]
    assert len(busy) == 1 and busy[0].status == 429  # reads 0..10 wait <= 10 s, the 12th would wait 11 s
    assert not isinstance(results[0], Exception)


async def test_pacer_never_two_calls_at_once():
    t = FakeTime()
    p = pacer(t, read_gap=0.0)
    active = peak = 0

    async def one():
        nonlocal active, peak
        async with p.slot(False):
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1

    await asyncio.gather(*[one() for _ in range(4)])
    assert peak == 1


def test_cache_ttl_and_drop(tmp_path):
    now = [1000.0]
    cache = KitchenCache(open_db(tmp_path / "n.db"), clock=lambda: now[0])
    cache.put("search:a", {"x": 1})
    cache.put("recipe:1", [1, 2])
    assert cache.get("search:a", TTL["search"]) == {"x": 1}
    now[0] += TTL["search"] + 1
    assert cache.get("search:a", TTL["search"]) is None
    assert cache.get("recipe:1", TTL["recipe"]) == [1, 2]
    cache.put("search:b", 1)
    cache.drop("search:")
    assert cache.get("search:b", 10**9) is None
    assert cache.get("recipe:1", TTL["recipe"]) == [1, 2]


def resp(status, **kw):
    return httpx.Response(status, request=httpx.Request("GET", "https://mc-api.tecpal.com/x"), **kw)


def test_api_message_surfaces():
    with pytest.raises(KitchenError) as e:
        raise_for_upstream(resp(403, json={"code": 40008, "message": "Invalid category"}), "search")
    assert e.value.status == 502
    assert "Invalid category (code 40008)" in e.value.message
    assert not e.value.login_needed


def test_opaque_403_is_login_needed():
    with pytest.raises(KitchenError) as e:
        raise_for_upstream(resp(403, text="denied"), "favorites")
    assert e.value.login_needed is True and e.value.status == 403
    assert "log in again" in e.value.message


def test_upstream_404_429_and_5xx():
    with pytest.raises(KitchenError) as e:
        raise_for_upstream(resp(404, json={"message": "Recipe not found"}), "recipe")
    assert e.value.status == 404
    with pytest.raises(KitchenError) as e:
        raise_for_upstream(resp(429), "recipe")
    assert e.value.status == 429
    with pytest.raises(KitchenError) as e:
        raise_for_upstream(resp(503), "recipe")
    assert e.value.status == 502 and "create" not in e.value.message
    post = httpx.Response(503, request=httpx.Request("POST", "https://x/y"))
    with pytest.raises(KitchenError) as e:
        raise_for_upstream(post, "create")
    assert "check before retrying" in e.value.message


def test_non_json_upstream_is_a_clear_error():
    with pytest.raises(KitchenError) as e:
        json_or_error(resp(200, text="<html>", headers={"content-type": "text/html"}), "search")
    assert e.value.status == 502 and "not JSON" in e.value.message


async def test_fake_tecpal_serves_fixtures_and_overrides():
    fake = FakeTecpal()
    out = fake_outbound(fake)
    r = await out.request("GET", "https://mc-api.tecpal.com/api/v1/recipes/filters", reason="kitchen.public")
    assert json_or_error(r, "filters")["code"] == 0
    img = await out.request("GET", "https://mc-web-user-content-cdn.tecpal.com/a.png", reason="kitchen.public")
    assert img.headers["content-type"] == "image/png" and img.content.startswith(b"\x89PNG")
    fake.override[("GET", "/api/v2/recipes/1905799")] = httpx.Response(503)
    r = await out.request("GET", "https://mc-api.tecpal.com/api/v2/recipes/1905799", reason="kitchen.public")
    assert r.status_code == 503 and len(fake.calls) == 3


def test_429_with_api_message_stays_429():
    req = httpx.Request("GET", "https://mc-api.tecpal.com/x")
    resp = httpx.Response(429, json={"code": 42900, "message": "Too many requests"}, request=req)
    with pytest.raises(KitchenError) as e:
        raise_for_upstream(resp, "search")
    assert e.value.status == 429 and "Too many requests" in e.value.message


def test_cache_get_ignores_corrupt_row(tmp_path):
    db = open_db(tmp_path / "n.db")
    cache = KitchenCache(db)
    db.execute("INSERT INTO kitchen_cache(key, value, fetched_at) VALUES('k', '{not json', ?)", (cache._clock(),))
    assert cache.get("k", 60) is None
