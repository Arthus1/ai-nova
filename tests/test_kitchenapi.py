import hashlib
import time
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from nova.api import create_app
from nova.kitchenapi import image_allowed
from nova.kitchen import Kitchen
from nova.kitchenhttp import Pacer
from nova.store import open_db

from kitchen_fakes import PNG, FakeTecpal, fake_outbound
from test_api import ApiShelf
from test_chat import FakeBrain

BASE = "http://127.0.0.1:4700"
CDN = "https://mc-web-user-content-cdn.tecpal.com/x.jpg"


def make(cfg, fake, **kw):
    app = create_app(cfg, shelf=ApiShelf(FakeBrain()), outbound=fake_outbound(fake), **kw)
    return TestClient(app, base_url=BASE)


@pytest.fixture
def fake():
    return FakeTecpal()


@pytest.fixture
def client(cfg, fake):
    with make(cfg, fake) as c:
        yield c


def test_search_route(client, fake):
    r = client.get("/api/kitchen/v1/search", params=[("q", "leczo"), ("category", "586"), ("category", "577")])
    assert r.status_code == 200 and isinstance(r.json()["recipes"], list)
    q = fake.calls[-1].url.params.get_list("filters[category][]")
    assert q == ["586", "577"]


def test_filters_route(client):
    assert client.get("/api/kitchen/v1/filters").status_code == 200


def test_recipe_route_and_404(client):
    ok = client.get("/api/kitchen/v1/recipes/1905799")
    assert ok.status_code == 200 and ok.json()["id"] == 1905799
    assert client.get("/api/kitchen/v1/recipes/1905799/reviews?page=1&size=5").status_code == 200
    gone = client.get("/api/kitchen/v1/recipes/5")
    assert gone.status_code == 404 and "error" in gone.json()


def test_image_proxy_serves_and_caches(client, fake):
    a = client.get("/api/kitchen/v1/img", params={"u": CDN})
    b = client.get("/api/kitchen/v1/img", params={"u": CDN})
    assert a.status_code == b.status_code == 200 and a.content == b.content == PNG
    assert a.headers["content-type"] == "image/png"
    assert a.headers["cache-control"] == "private, max-age=2592000"
    assert len(fake.calls) == 1


def test_image_proxy_refetches_old_file(client, fake, cfg):
    client.get("/api/kitchen/v1/img", params={"u": CDN})
    for f in (cfg.kitchen_dir / "img").iterdir():
        old = time.time() - 31 * 86400
        import os
        os.utime(f, (old, old))
    client.get("/api/kitchen/v1/img", params={"u": CDN})
    assert len(fake.calls) == 2


@pytest.mark.parametrize("url", [
    "http://mc-web-user-content-cdn.tecpal.com/x.jpg",
    "https://tecpal.com.evil.test/x.jpg",
    "https://storage.googleapis.com/other-bucket/x.jpg",
    "https://example.com/x.jpg",
    "https://storage.googleapis.com/mc-recipe-web-x/../other/x.jpg",
    "https://storage.googleapis.com/mc-recipe-web-x/%2e%2e/other/x.jpg",
    "https://storage.googleapis.com/mc-recipe-web-x/..%2fother/x.jpg",
    "https://mc-web-user-content-cdn.tecpal.com:8443/x.jpg",
])
def test_image_proxy_rejects(client, fake, url):
    r = client.get("/api/kitchen/v1/img", params={"u": url})
    assert r.status_code == 400 and r.json() == {"error": "That image host is not allowed."}
    assert fake.calls == []


def test_image_allowed_hosts():
    assert image_allowed("https://storage.googleapis.com/mc-recipe-web-prod/a.jpg")
    assert image_allowed("https://mc-recipe-web-user-prod.storage.googleapis.com/a.jpg")
    assert image_allowed("https://mc-web-content-cdn.tecpal.com/a.jpg")
    assert not image_allowed("https://user@mc-web-content-cdn.tecpal.com@evil.test/a.jpg")


@pytest.mark.parametrize("resp", [
    httpx.Response(302, headers={"location": "https://example.com/x"}),
    httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"}),
    httpx.Response(200, content=b"<svg/>", headers={"content-type": "image/svg+xml"}),
    httpx.Response(200, content=b"x", headers={"content-type": "image/x-icon"}),
    httpx.Response(200, content=b"0" * (6 * 1024 * 1024), headers={"content-type": "image/png"}),
])
def test_image_proxy_refuses_redirect_and_non_image_and_huge(client, fake, cfg, resp):
    fake.override[("GET", "/x.jpg")] = resp
    r = client.get("/api/kitchen/v1/img", params={"u": CDN})
    assert r.status_code == 502
    img = cfg.kitchen_dir / "img"
    assert not img.exists() or list(img.iterdir()) == []


def test_image_cache_cap_evicts_oldest(cfg, fake, monkeypatch):
    from nova import kitchenapi
    monkeypatch.setattr(kitchenapi, "CACHE_CAP", 3 * len(PNG) + 100)
    names = []
    with make(cfg, fake) as c:
        for i in range(5):
            u = f"https://mc-web-user-content-cdn.tecpal.com/{i}.jpg"
            fake.override[("GET", f"/{i}.jpg")] = httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
            c.get("/api/kitchen/v1/img", params={"u": u})
            names.append(hashlib.sha256(u.encode()).hexdigest())
            time.sleep(0.02)
    folder = cfg.kitchen_dir / "img"
    left = {f.name for f in folder.iterdir()}
    assert names[4] in left and names[4] + ".type" in left  # the newest stays
    assert names[0] not in left and names[0] + ".type" not in left  # the oldest went with its sidecar
    for n in names:
        assert (n in left) == (n + ".type" in left)


def test_cache_hit_race_is_a_miss(client, fake, cfg):
    client.get("/api/kitchen/v1/img", params={"u": CDN})
    side = next(f for f in (cfg.kitchen_dir / "img").iterdir() if f.suffix == ".type")
    orig = type(side).read_text

    def vanish(self, *a, **kw):
        self.unlink()
        return orig(self, *a, **kw)
    import pathlib
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(pathlib.Path, "read_text", vanish)
        r = client.get("/api/kitchen/v1/img", params={"u": CDN})
    assert r.status_code == 200 and len(fake.calls) == 2


def test_busy_is_429(cfg, fake):
    pacer = Pacer(max_wait=0)
    pacer._last_start = time.monotonic() + 100  # a slot is held
    kitchen = Kitchen(cfg, fake_outbound(fake), open_db(cfg.db_path), pacer=pacer)
    with make(cfg, fake, kitchen=kitchen) as c:
        r = c.get("/api/kitchen/v1/search?q=x")
        assert r.status_code == 429 and "busy" in r.json()["error"]
        assert c.get("/api/kitchen/v1/img", params={"u": CDN}).status_code == 429


def test_switched_off(cfg, fake):
    with make(replace(cfg, kitchen_enabled=False), fake) as c:
        r = c.get("/api/kitchen/v1/filters")
        assert r.status_code == 404 and r.json() == {"error": "Kitchen is switched off."}


@pytest.mark.parametrize("ctype", ["image/jpeg", "image/png", "image/webp", "image/gif"])
def test_image_proxy_accepts_the_four_raster_types(client, fake, ctype):
    fake.override[("GET", "/x.jpg")] = httpx.Response(200, content=PNG, headers={"content-type": ctype})
    r = client.get("/api/kitchen/v1/img", params={"u": CDN})
    assert r.status_code == 200 and r.headers["content-type"] == ctype


def test_reviews_size_is_clamped(client, fake):
    client.get("/api/kitchen/v1/recipes/1905799/reviews", params={"size": 999})
    client.get("/api/kitchen/v1/recipes/1905799/reviews", params={"size": -3})
    assert [c.url.params.get("size") for c in fake.calls] == ["50", "1"]


def test_image_proxy_refetches_a_cached_svg(client, fake, cfg):
    name = hashlib.sha256(CDN.encode()).hexdigest()
    folder = cfg.kitchen_dir / "img"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(b"<svg onload=alert(1)/>")
    (folder / (name + ".type")).write_text("image/svg+xml")
    r = client.get("/api/kitchen/v1/img", params={"u": CDN})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and len(fake.calls) == 1


def test_search_route_source_filter(client, fake):
    r = client.get("/api/kitchen/v1/search", params={"q": "leczo", "source": "official"})
    assert r.status_code == 200 and r.json()["recipes"][0]["source"] == "member"  # fake ignores the filter
    assert fake.calls[-1].url.params.get_list("filters[source]") == ["official"]
    bad = client.get("/api/kitchen/v1/search", params={"source": "nope"})
    assert bad.status_code == 400 and "error" in bad.json()
