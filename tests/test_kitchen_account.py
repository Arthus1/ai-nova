import json
import logging
import time

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from nova import kitchenapi
from nova.kitchen import Kitchen
from nova.kitchenauth import Session
from nova.kitchencapture import scrub_personal
from nova.kitchenhttp import KitchenError, Pacer
from nova.store import open_db

from kitchen_fakes import FakeTecpal, fake_outbound, fixture

SECRET = "SECRET123"
BASE = "/api/kitchen/v1"


def save_session(cfg):
    cfg.kitchen_dir.mkdir(parents=True, exist_ok=True)
    (cfg.kitchen_dir / "storage_state.json").write_text(json.dumps({"cookies": [
        {"name": "wordpress_logged_in_x", "value": SECRET, "domain": ".monsieur-cuisine.com"}]}))


class Proc:
    def __init__(self):
        self.done = False

    def poll(self):
        return 0 if self.done else None


def build(cfg, now=None, launch=None):
    fake = FakeTecpal()
    session = Session(cfg, clock=now or time.time)
    k = Kitchen(cfg, fake_outbound(fake), open_db(cfg.db_path), Pacer(0, 0), session=session)
    app = FastAPI()
    app.include_router(kitchenapi.router(cfg, open_db(cfg.db_path), k.outbound, kitchen=k, launch=launch))
    return k, fake, session, TestClient(app, base_url="http://127.0.0.1:4700")


async def test_proxy_sends_browser_headers_and_cookie(cfg):
    save_session(cfg)
    k, fake, session, _ = build(cfg)
    await k.proxy("api/v1/users", "GET")
    body, req = fake.proxy_calls[0]
    assert body == {"endpoint": "api/v1/users", "lang": "pl-PL", "method": "GET"}
    h = req.headers
    assert h["cookie"] == f"wordpress_logged_in_x={SECRET}"
    assert h["device-type"] == "web" and h["x-request-id"] and "Mozilla" in h["user-agent"]
    assert h["origin"] == "https://www.monsieur-cuisine.com"
    assert h["referer"] == "https://www.monsieur-cuisine.com/pl/"
    assert h["accept-language"] == "pl-PL" and "application/json" in h["accept"]
    assert {c["reason"] for c in k.outbound.connections()} == {"kitchen.account"}
    assert session.status()["state"] == "logged_in"
    assert not k.outbound._client.cookies  # nothing stored on the shared client


async def test_me_has_no_email(cfg):
    save_session(cfg)
    k, *_ = build(cfg)
    assert await k.me() == {"id": 999001, "name": "Test Owner"}


async def test_favorites_use_translation_id(cfg):
    save_session(cfg)
    k, fake, *_ = build(cfg)
    page = await k.favorites(1, 20)
    assert page.total == 2 and page.recipes[0].translation_id
    assert fake.proxy_calls[0][0]["endpoint"].startswith("api/v2/bookmarks/recipe/details/page/1/size/20")
    await k.favorite_add(5187876)
    await k.favorite_remove(5187876)
    add, rem = fake.proxy_calls[1][0], fake.proxy_calls[2][0]
    assert (add["method"], add["payload"]) == ("POST", {"bookmarkItem": [{"translationId": 5187876}]})
    assert rem["method"] == "PUT" and rem["endpoint"] == "api/v2/bookmarks/recipe"
    assert rem["payload"] == {"bookmarkItem": [{"translationId": 5187876, "isActive": False, "forceDelete": True}]}


async def test_favorites_page_shape_normalises(cfg):
    save_session(cfg)
    k, fake, *_ = build(cfg)
    fake.override[("POST", "/proxy-api")] = httpx.Response(200, json=fixture("proxy-bookmarks.json"))
    page = await k.favorites(1, 50)
    assert [c.id for c in page.recipes] == [278707, 128825]
    assert page.recipes[0].name == "Francuska tarta z cukinią"
    assert page.recipes[0].translation_id == 118930
    assert page.recipes[0].image.startswith("/api/kitchen/v1/img?u=https%3A%2F%2F")
    assert page.total == 60 and page.total_pages == 20


async def test_favorites_skips_deleted_and_malformed(cfg, caplog):
    save_session(cfg)
    k, fake, *_ = build(cfg)
    page = fixture("proxy-bookmarks.json")
    good = page["data"]["bookmarks"]
    page["data"]["bookmarks"] = [
        good[0],
        {"translationId": 1, "lastUpdated": "x", "recipe": None},
        {"translationId": 2, "recipe": {**good[1]["recipe"], "isDeleted": True}},
        {"translationId": 3, "recipe": {"name": "no id"}},
        {"translationId": 4, "recipe": {**good[1]["recipe"], "categories": [None]}},
        "junk",
        good[1]["recipe"],  # bare recipe object still works
    ]
    fake.override[("POST", "/proxy-api")] = httpx.Response(200, json=page)
    with caplog.at_level(logging.DEBUG):
        page = await k.favorites(1, 50)
    assert [c.id for c in page.recipes] == [278707, 128825]
    assert "skipped 5" in caplog.text and "Francuska" not in caplog.text


async def test_favorites_unusable_shape_is_502(cfg):
    save_session(cfg)
    k, fake, _, c = build(cfg)
    fake.override[("POST", "/proxy-api")] = httpx.Response(200, json={"code": 0, "data": {"bookmarks": "oops"}})
    with pytest.raises(KitchenError) as e:
        await k.favorites()
    assert e.value.status == 502
    assert str(e.value) == "Monsieur Cuisine answered in an unexpected shape (favorites)."
    assert c.get(f"{BASE}/favorites").status_code == 502


@pytest.mark.parametrize("call,what", [("favorites", "favorites"), ("my_recipes", "my recipes")])
@pytest.mark.parametrize("data", [[], "x"])
async def test_non_dict_data_is_502(cfg, call, what, data):
    save_session(cfg)
    k, fake, *_ = build(cfg)
    fake.override[("POST", "/proxy-api")] = httpx.Response(200, json={"code": 0, "data": data})
    with pytest.raises(KitchenError) as e:
        await getattr(k, call)()
    assert e.value.status == 502 and f"unexpected shape ({what})" in e.value.message


@pytest.mark.parametrize("call", ["favorites", "my_recipes"])
async def test_non_dict_body_is_502(cfg, call):
    save_session(cfg)
    k, fake, *_ = build(cfg)
    fake.override[("POST", "/proxy-api")] = httpx.Response(200, json=[1])
    with pytest.raises(KitchenError) as e:
        await getattr(k, call)()
    assert e.value.status == 502


async def test_my_recipes_skips_malformed_and_unusable_is_502(cfg, caplog):
    save_session(cfg)
    k, fake, *_ = build(cfg)
    good = fixture("proxy-my-recipes.json")
    items = good["data"]["recipes"]
    good["data"]["recipes"] = [items[0], {"title": "no id"}, "junk", {**items[1], "id": None}]
    fake.override[("POST", "/proxy-api")] = httpx.Response(200, json=good)
    page = await k.my_recipes()
    assert [c.id for c in page.recipes] == [items[0]["id"]]
    good["data"]["recipes"] = [{"title": "no id"}, "junk"]
    fake.override[("POST", "/proxy-api")] = httpx.Response(200, json=good)
    with caplog.at_level(logging.WARNING):
        assert (await k.my_recipes(page=2)).recipes == []
    assert "every one of 2 items" in caplog.text
    good["data"]["recipes"] = "oops"
    fake.override[("POST", "/proxy-api")] = httpx.Response(200, json=good)
    with pytest.raises(KitchenError) as e:
        await k.my_recipes(page=3)
    assert e.value.status == 502 and "(my recipes)" in e.value.message


async def test_no_session_is_login_needed(cfg):
    k, fake, _, c = build(cfg)
    with pytest.raises(KitchenError) as e:
        await k.favorites()
    assert e.value.login_needed and not fake.proxy_calls
    r = c.get(f"{BASE}/favorites")
    assert r.status_code == 403 and r.json()["kitchen"] == "login_needed"


def test_expired_session_is_login_needed_without_cookie_values(cfg, caplog):
    save_session(cfg)
    k, fake, session, c = build(cfg)
    fake.override[("POST", "/proxy-api")] = httpx.Response(401, text="Unauthorized")
    with caplog.at_level(logging.DEBUG):
        r = c.get(f"{BASE}/favorites")
    assert r.status_code == 403 and r.json()["kitchen"] == "login_needed"
    assert SECRET not in r.text and SECRET not in caplog.text
    assert session.status()["state"] == "expired"


def test_cookie_never_in_success_responses(cfg, caplog):
    save_session(cfg)
    _, _, _, c = build(cfg)
    with caplog.at_level(logging.DEBUG):
        texts = [c.get(f"{BASE}/favorites").text, c.get(f"{BASE}/session").text,
                 c.post(f"{BASE}/favorites", json={"translation_id": 1}).text,
                 c.delete(f"{BASE}/favorites/1").text]
    assert all(SECRET not in t for t in texts) and SECRET not in caplog.text


def test_favorite_routes(cfg):
    save_session(cfg)
    _, fake, _, c = build(cfg)
    assert c.get(f"{BASE}/favorites", params={"page": 1, "size": 5}).json()["total"] == 2
    assert c.post(f"{BASE}/favorites", json={"translation_id": 7}).status_code == 200
    assert c.delete(f"{BASE}/favorites/7").status_code == 200
    assert [b["method"] for b, _ in fake.proxy_calls] == ["GET", "POST", "PUT"]
    assert c.post(f"{BASE}/favorites", json={}).status_code == 422


def test_session_route_checks_at_most_every_10_min(cfg):
    save_session(cfg)
    now = [1000.0]
    _, fake, _, c = build(cfg, now=lambda: now[0])
    first = c.get(f"{BASE}/session").json()
    assert first["state"] == "logged_in" and first["user"] == {"name": "Test Owner"}
    assert "email" not in json.dumps(first) and first["login_running"] is False
    again = c.get(f"{BASE}/session").json()
    assert len(fake.proxy_calls) == 1 and "user" not in again
    now[0] += 601
    c.get(f"{BASE}/session")
    assert len(fake.proxy_calls) == 2


def test_session_route_without_login_makes_no_call(cfg):
    _, fake, _, c = build(cfg)
    assert c.get(f"{BASE}/session").json()["state"] == "never" and not fake.proxy_calls


def test_login_route_refuses_second_start(cfg):
    procs = []

    def launch():
        procs.append(Proc())
        return procs[-1]

    _, _, _, c = build(cfg, launch=launch)
    r = c.post(f"{BASE}/session/login")
    assert r.status_code == 202 and r.json() == {"started": True}
    assert c.get(f"{BASE}/session").json()["login_running"] is True
    r = c.post(f"{BASE}/session/login")
    assert r.status_code == 409 and r.json() == {"error": "A login window is already open."}
    procs[0].done = True
    assert c.post(f"{BASE}/session/login").status_code == 202 and len(procs) == 2


def test_default_launcher_uses_filtered_session_env(cfg, monkeypatch):
    seen = {}

    class P:
        def poll(self):
            return None

    def popen(cmd, **kw):
        seen.update(cmd=cmd, **kw)
        return P()

    monkeypatch.setattr(kitchenapi.subprocess, "Popen", popen)
    env = "DISPLAY=:7\nPATH=/evil\nWAYLAND_DISPLAY=wayland-9\nSECRET_TOKEN=x\n"
    kitchenapi.spawn_login(cfg, read_env=lambda: env)
    assert seen["cmd"][-3:] == ["nova.cli", "kitchen", "login"] and seen["start_new_session"] is True
    assert seen["env"]["DISPLAY"] == ":7" and seen["env"]["WAYLAND_DISPLAY"] == "wayland-9"
    assert seen["env"].get("SECRET_TOKEN") is None and seen["env"]["PATH"] != "/evil"
    assert (cfg.kitchen_dir / "login-run.log").exists()


def test_scrub_personal():
    raw = {"data": {"user": {"id": 5, "name": "Jan", "email": "a@b.c", "avatar": "http://x", "language": "pl"},
                    "recipes": [{"id": 1, "name": "Zupa", "author": {"id": 9, "name": "Ola", "avatar": "u"},
                                 "phone_number": "1", "accessToken": "t", "homeAddress": "x"}]}}
    out = scrub_personal(raw)
    s = json.dumps(out)
    for leak in ("Jan", "a@b.c", "http://x", "Ola", "\"t\"", "homeAddress\": \"x"):
        assert leak not in s
    assert out["data"]["recipes"][0]["name"] == "Zupa" and out["data"]["user"]["language"] == "pl"
    assert raw["data"]["user"]["name"] == "Jan"  # input untouched


async def test_capture_writes_scrubbed_files_and_skips_missing(cfg, tmp_path):
    from nova.kitchencapture import capture
    save_session(cfg)
    fake = FakeTecpal()
    sleeps, said = [], []

    async def sleep(s):
        sleeps.append(s)

    names = await capture(cfg, outbound=fake_outbound(fake), out_dir=tmp_path / "cap", sleep=sleep, say=said.append)
    assert names == ["proxy-users.json", "proxy-bookmarks-page-1.json", "proxy-my-recipes.json",
                     "proxy-my-recipe-detail.json", "proxy-ingredient-search.json", "proxy-creation-guide.json"]
    text = (tmp_path / "cap" / "proxy-users.json").read_text()
    assert "Test Owner" not in text and "example.invalid" not in text
    assert sleeps and set(sleeps) == {1.5}
    assert SECRET not in "".join(said)


async def test_json_401_is_login_needed_and_expired(cfg):
    save_session(cfg)
    k, fake, session, _ = build(cfg)
    fake.override[("POST", "/proxy-api")] = httpx.Response(401, json={"code": 40101, "message": "Something odd"})
    with pytest.raises(KitchenError) as e:
        await k.me()
    assert e.value.login_needed and session.status()["state"] == "expired"


async def test_json_403_business_error_is_not_login(cfg):
    save_session(cfg)
    k, fake, session, _ = build(cfg)
    fake.override[("POST", "/proxy-api")] = httpx.Response(403, json={"code": 40008, "message": "Invalid category"})
    with pytest.raises(KitchenError) as e:
        await k.me()
    assert not e.value.login_needed and e.value.status == 502 and "Invalid category" in e.value.message
    assert session.status()["state"] == "unknown"
    fake.override[("POST", "/proxy-api")] = httpx.Response(403, json={"message": "Session expired"})
    with pytest.raises(KitchenError) as e:
        await k.me()
    assert e.value.login_needed and session.status()["state"] == "expired"


async def test_body_code_error_is_502_and_not_logged_in(cfg):
    save_session(cfg)
    k, fake, session, _ = build(cfg)
    fake.override[("POST", "/proxy-api")] = httpx.Response(200, json={"code": 40009, "message": "Nope"})
    with pytest.raises(KitchenError) as e:
        await k.me()
    assert e.value.status == 502 and "Nope" in e.value.message and session.status()["state"] == "unknown"


async def test_set_cookie_never_sticks_to_shared_client(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    fake.override[("POST", "/proxy-api")] = httpx.Response(
        200, json={"code": 0, "data": {"user": {"id": 1, "name": "x"}}},
        headers={"set-cookie": "bm_x=JAR; Domain=.monsieur-cuisine.com; Path=/"})
    await k.me()
    assert not k.outbound._client.cookies
    await k.me()
    assert fake.calls[1].headers["cookie"] == f"wordpress_logged_in_x={SECRET}"


def test_transient_error_in_session_route_keeps_state(cfg):
    save_session(cfg)
    now = [1000.0]
    _, fake, session, c = build(cfg, now=lambda: now[0])
    session.mark("logged_in")
    now[0] += 700
    fake.override[("POST", "/proxy-api")] = httpx.Response(500, text="boom")
    assert c.get(f"{BASE}/session").json()["state"] == "logged_in"
    assert len(fake.calls) == 1
    c.get(f"{BASE}/session")
    assert len(fake.calls) == 1 and not session.needs_check()


def test_scrub_person_names_and_dates():
    out = scrub_personal({"data": {"firstName": "Jan", "lastName": "Kowalski", "nickname": "jk",
                                   "birthday": "1990-01-01", "language": "pl-PL", "notes": None}}, True)
    s = json.dumps(out)
    for leak in ("Jan", "Kowalski", "jk", "1990"):
        assert leak not in s
    assert out["data"]["language"] == "pl-PL" and out["data"]["notes"] is None


def test_scrub_personal_replaces_sensitive_containers_whole():
    out = scrub_personal({"addresses": [{"street": "x", "city": "c", "zip": "z"}], "address": {"city": "y"},
                          "tokens": {"a": "b"}, "name": "Zupa"})
    assert out["addresses"] == "<scrubbed>" and out["address"] == "<scrubbed>" and out["tokens"] == "<scrubbed>"
    assert out["name"] == "Zupa"


async def test_capture_dir_and_files_are_private(cfg, tmp_path):
    from nova.kitchencapture import capture
    save_session(cfg)

    async def sleep(_):
        return None

    out = tmp_path / "cap"
    names = await capture(cfg, outbound=fake_outbound(FakeTecpal()), out_dir=out, sleep=sleep, say=lambda _: None)
    assert out.stat().st_mode & 0o777 == 0o700
    assert names and all((out / n).stat().st_mode & 0o777 == 0o600 for n in names)


def _transport_fails(fake, endpoint_part, exc):
    orig = fake._proxy

    def proxy(request):
        if endpoint_part in json.loads(request.content)["endpoint"]:
            raise exc
        return orig(request)
    fake._proxy = proxy


async def test_proxy_read_timeout_is_502_did_not_answer(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    _transport_fails(fake, "bookmarks", httpx.ReadTimeout("slow"))
    with pytest.raises(KitchenError) as e:
        await k.favorites()
    assert e.value.status == 502 and "did not answer" in e.value.message and "GET" in e.value.message
    assert "may have succeeded" not in e.value.message.lower()


async def test_proxy_write_transport_error_says_check_before_retrying(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    _transport_fails(fake, "bookmarks", httpx.ConnectError("down"))
    with pytest.raises(KitchenError) as e:
        await k.favorite_add(12)
    assert e.value.status == 502 and "did not answer" in e.value.message
    assert "It may have succeeded; check before retrying." in e.value.message


def test_favorites_size_is_clamped(cfg):
    save_session(cfg)
    k, fake, _, c = build(cfg)
    c.get(f"{BASE}/favorites", params={"size": 500})
    c.get(f"{BASE}/favorites", params={"size": 0})
    sizes = [body["endpoint"].split("/size/")[1].split("?")[0] for body, _ in fake.proxy_calls if "/size/" in body["endpoint"]]
    assert sizes == ["50", "1"]
