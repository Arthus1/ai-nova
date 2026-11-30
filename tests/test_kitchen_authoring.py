import base64
import json

import pytest

from nova.kitchen import RecipeEdit
from nova.kitchendevices import PROGRAMS, build_nutrients, build_steps, merge_nutrients
from nova.kitchenhttp import KitchenError

from kitchen_fakes import fixture
from test_kitchen_account import BASE, build, save_session
from test_kitchen_myrecipes import calls


async def no_sleep(_):
    return None


async def test_options_need_referer_prefix_and_are_cached(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    first = await k.creation_options()
    again = await k.creation_options()
    assert len(fake.ajax_calls) == 1 and first == again
    req = fake.ajax_calls[0]
    assert req.headers["referer"] == "https://www.monsieur-cuisine.com/pl/create-recipe"
    assert req.headers["cookie"].startswith("wordpress_logged_in_x=")
    assert req.content == b"action=load_recipe_post"
    assert first["complexity_levels"] == [{"id": 1, "name": "łatwe", "level": 1}, {"id": 2, "name": "trudne", "level": 3}]
    assert first["categories"] == [{"id": 230, "name": "Zupy"}] and first["serving_units"] == ["porcje"]
    assert first["ingredient_units"][0] == {"name": "gram", "short_name": "g"}
    assert first["device_types"] == [{"id": 13, "name": "Monsieur Cuisine Smart", "slug": "mc-smart"}]
    assert first["programs"] == PROGRAMS and "customized" in {p["id"] for p in PROGRAMS}


async def test_options_login_needed_without_session(cfg):
    k, *_ = build(cfg)
    with pytest.raises(KitchenError) as e:
        await k.creation_options()
    assert e.value.login_needed


async def test_ingredient_search(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    out = await k.ingredients("marchew ä", limit=5)
    assert out == [{"id": 31, "name": "marchew", "unit": "g"}, {"id": 32, "name": "marchewka baby", "unit": None}]
    assert calls(fake)[0][1] == "api/v1/ingredients/quick-search?q=marchew+%C3%A4&count=5"
    assert await k.ingredients("  ") == [] and len(calls(fake)) == 1


def test_build_steps_matches_pgreda():
    out = build_steps([
        {"title": "Mieszaj", "text": "Gotuj.", "program": "customized", "temperature_celsius": 100,
         "speed": 2, "time_seconds": 300, "reverse": True},
        {"text": "Para.", "program": "steaming", "time_seconds": 600},
        "Tylko tekst",
    ], "pl-PL")
    assert out == [
        {"title": "Mieszaj", "description": "Gotuj.", "mode": {"type": "customized", "modeSetting": None, "deviceSettings": [
            {"order": 0, "time": 300, "speed": 2, "temperature": 100, "clockwise": False}]}},
        {"title": "Krok 2", "description": "Para.", "mode": {"type": "steaming", "modeSetting": None, "deviceSettings": [
            {"order": 0, "time": 600}]}},
        {"title": "Krok 3", "description": "Tylko tekst"},
    ]
    eggs = build_steps([{"program": "cooking_eggs", "egg_size": "large", "egg_texture": "waxySoft"}], "en")[0]["mode"]
    assert eggs == {"type": "cooking_eggs", "modeSetting": {"size": "large", "texture": "waxy_soft"},
                    "deviceSettings": [{"order": 0, "time": 780}]}
    with pytest.raises(ValueError):
        build_steps([{"program": "sous_vide"}], "en")
    assert build_nutrients(10.6, None, 3, 0.4) == [
        {"name": "calories", "amount": 11, "unit": "kCal"}, {"name": "carbohydrate", "amount": 3, "unit": "g"},
        {"name": "fat", "amount": 0, "unit": "g"}]
    assert merge_nutrients([{"name": "protein", "amount": 9, "unit": "g"}], 1, None, None, None) == [
        {"name": "protein", "amount": 9, "unit": "g"}, {"name": "calories", "amount": 1, "unit": "kCal"}]


async def test_create_recipe_payload(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    out = await k.create_recipe(RecipeEdit(
        name="Nowa", description="Opis", tips="Rada", complexity=1, category_ids=[230], servings=4,
        serving_unit="porcje", prep_min=10, duration_min=40, nutrients={"calories": 200},
        ingredient_groups=[{"ingredients": [{"name": "marchew", "amount": 2, "unit": "szt.", "ingredient_id": 31}]}],
        steps=[{"text": "Gotuj.", "program": "steaming", "time_seconds": 600}]))
    post, put = [c for c in calls(fake) if c[0] in ("POST", "PUT")]
    base = {"status": "draft", "source": "member", "languageLocale": "pl-PL", "deviceTypeIds": [13], "title": "Nowa",
            "allowSocialSharing": False, "nutrients": [{"name": "calories", "amount": 200, "unit": "kCal"}],
            "description": "Opis", "hintsAndTips": "Rada", "complexityId": 1, "categoryIds": [230]}
    assert post[1] == "api/v3/auth/user/recipes/" and post[2] == base
    assert put[1] == "api/v3/auth/user/recipes/5000"
    assert put[2] == {**base, "servingSizes": [{
        "isDefault": True, "amount": 4, "unit": "porcje", "instruction": "", "preparationTime": 10, "readyInTime": 40,
        "steps": [{"title": "Krok 1", "description": "Gotuj.", "mode": {
            "type": "steaming", "modeSetting": None, "deviceSettings": [{"order": 0, "time": 600}]}}],
        "ingredientGroups": [{"name": "Składniki ogólne", "isDefault": True, "order": 0, "ingredients": [
            {"name": "marchew", "amount": "2", "unit": "szt.", "order": 0, "systemIngredientId": 31}]}]}]}
    assert fake.proxy_calls[0][1].headers["referer"].endswith("/pl/create-recipe")
    assert out.id == 5000 and out.own and out.status == "draft"


async def test_create_title_only_is_one_call(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    await k.create_recipe(RecipeEdit(name="Goła"))
    assert [c[0] for c in calls(fake)] == ["POST", "GET"]
    with pytest.raises(KitchenError) as e:
        await k.create_recipe(RecipeEdit(description="x"))
    assert e.value.status == 400


async def test_create_bad_step_creates_nothing(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    with pytest.raises(KitchenError) as e:
        await k.create_recipe(RecipeEdit(name="X", steps=[{"program": "bogus"}]))
    assert e.value.status == 400 and "bogus" in e.value.message and not fake.proxy_calls


async def test_create_5xx_says_may_have_succeeded(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    fake.fail_create = 500
    with pytest.raises(KitchenError) as e:
        await k.create_recipe(RecipeEdit(name="X"))
    assert e.value.status == 502 and "may have" in e.value.message and "retry shortly" not in e.value.message
    assert len(calls(fake, "POST")) == 1  # never retried
    fake.fail_create = 503  # keyed on the status, not on the text
    with pytest.raises(KitchenError) as e:
        await k.create_recipe(RecipeEdit(name="X"))
    assert "may have" in e.value.message


async def test_create_details_failure_names_the_draft(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    fake.own.pop(5000, None)
    orig = fake._own

    def own(body, endpoint, method):
        if method == "PUT":
            import httpx
            return httpx.Response(400, json={"code": 4001, "message": "bad serving"})
        return orig(body, endpoint, method)
    fake._own = own
    with pytest.raises(KitchenError) as e:
        await k.create_recipe(RecipeEdit(name="X", servings=2))
    assert "5000" in e.value.message and "draft" in e.value.message


async def test_edit_without_steps_keeps_raw_steps_byte_identical(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    raw = fixture("proxy-my-recipe-4242.json")["data"]["recipe"]["servingSizes"][0]["steps"]
    await k.edit_recipe(4242, RecipeEdit(name="Inna", servings=2))
    sent = calls(fake, "PUT")[0][2]["servingSizes"][0]["steps"]
    want = [{k_: v for k_, v in st.items() if k_ != "id"} for st in raw]
    assert json.dumps(sent, sort_keys=True) == json.dumps(want, sort_keys=True)


async def test_edit_with_steps_rebuilds_every_step(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    await k.edit_recipe(4242, RecipeEdit(steps=[{"text": "Jedyny", "program": "roasting", "temperature_celsius": 120, "time_seconds": 60}]))
    sent = calls(fake, "PUT")[0][2]["servingSizes"][0]["steps"]
    assert sent == [{"title": "Krok 1", "description": "Jedyny", "mode": {
        "type": "roasting", "modeSetting": None, "deviceSettings": [{"order": 0, "time": 60, "temperature": 120}]}}]
    with pytest.raises(Exception):
        RecipeEdit(steps=[{"description": "raw api dict"}])  # extra keys are refused now


async def test_own_recipe_steps_expose_device_program(cfg):
    save_session(cfg)
    k, *_ = build(cfg)
    d = await k.my_recipe(4242)
    assert d.servings[0].steps[0].device.mode == "scale" and d.servings[0].steps[0].device.weight == 10
    assert d.servings[0].steps[1].device is None


PNG = base64.b64encode(b"\x89PNG-bytes").decode()


async def test_photo_upload_flow_and_limits(cfg):
    save_session(cfg)
    k, fake, _, c = build(cfg)
    k._sleep = no_sleep
    fake.media_status = ["1", "2", "3"]
    out = await k.upload_photo(4242, b"\x89PNG-bytes", "image/png")
    seq = [(m, e.split("?")[0]) for m, e, _ in calls(fake)]
    assert seq == [("GET", OWN), ("POST", "api/v1/media/image/upload-url"), ("GET", "api/v1/media"),
                   ("GET", "api/v1/media"), ("GET", "api/v1/media"), ("PUT", OWN), ("GET", OWN)]
    up = calls(fake, "POST")[0][2]
    assert up["mimeType"] == "image/png" and up["fileName"].endswith(".png")
    put_bytes = fake.uploads[0]
    assert put_bytes.content == b"\x89PNG-bytes" and put_bytes.headers["content-type"] == "image/png"
    assert put_bytes.headers["x-goog-meta-a"] == "b" and "cookie" not in put_bytes.headers
    ref = {"portraitMediaId": None, "landscapeMediaId": 900, "portraitIsAiGenerated": False, "landscapeIsAiGenerated": False}
    sent = calls(fake, "PUT")[0][2]
    assert sent["thumbnail"] == ref and sent["detailsImage"] == ref and sent["title"] == "Moja zupa"
    assert out["media_id"] == 900 and out["recipe"]["id"] == 4242

    for bad in ({"data_base64": PNG, "mime": "image/gif"}, {"data_base64": "!!!", "mime": "image/png"},
                {"data_base64": "", "mime": "image/png"},
                {"data_base64": base64.b64encode(b"x" * (10 * 1024 * 1024 + 1)).decode(), "mime": "image/png"}):
        assert c.post(f"{BASE}/my-recipes/4242/photo", json=bad).status_code == 400
    assert len(fake.uploads) == 1  # none of the bad ones went out
    ok = c.post(f"{BASE}/my-recipes/4242/photo", json={"data_base64": PNG, "mime": "image/webp"})
    assert ok.status_code == 200 and len(fake.uploads) == 2


OWN = "api/v3/auth/user/recipes/4242"


async def test_photo_gives_up_after_five_polls(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    delays = []

    async def rec(d):
        delays.append(d)
    k._sleep = rec
    fake.media_status = ["1"]
    with pytest.raises(KitchenError) as e:
        await k.upload_photo(4242, b"x", "image/jpeg")
    assert e.value.status == 504
    assert len([c for c in calls(fake) if c[1].startswith("api/v1/media?")]) == 5
    assert delays == [2.0] * 4 and not calls(fake, "PUT")


def test_authoring_routes(cfg):
    save_session(cfg)
    k, fake, _, c = build(cfg)
    assert c.get(f"{BASE}/authoring/options").json()["programs"]
    assert c.get(f"{BASE}/authoring/ingredients", params={"q": "marchew"}).json()[0]["id"] == 31
    r = c.post(f"{BASE}/my-recipes", json={"name": "Z trasy"})
    assert r.status_code == 201 and r.json()["id"] == 5000
    assert c.post(f"{BASE}/my-recipes", json={"name": "x", "bogus": 1}).status_code == 422


def _raising(fake, method_name):
    import httpx
    orig = fake._proxy

    def proxy(request):
        if json.loads(request.content).get("method") == method_name and "recipes" in json.loads(request.content)["endpoint"]:
            raise httpx.ReadTimeout("slow")
        return orig(request)
    fake._proxy = proxy


async def test_create_timeout_says_may_have_succeeded(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    _raising(fake, "POST")
    with pytest.raises(KitchenError) as e:
        await k.create_recipe(RecipeEdit(name="X"))
    assert e.value.status == 502 and "may have succeeded" in e.value.message and "retrying" in e.value.message


async def test_create_details_timeout_names_the_draft(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    _raising(fake, "PUT")
    with pytest.raises(KitchenError) as e:
        await k.create_recipe(RecipeEdit(name="X", servings=2))
    assert e.value.status == 502 and "5000" in e.value.message and "draft" in e.value.message


async def test_fractional_temperature_reads_back(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    d = await k.create_recipe(RecipeEdit(name="X", steps=[
        {"text": "a", "program": "sous_vide", "temperature_celsius": 37.5, "time_seconds": 60},
        {"text": "b", "program": "scale", "weight_grams": 12.5}]))
    sent = calls(fake, "PUT")[0][2]["servingSizes"][0]["steps"]
    assert sent[0]["mode"]["deviceSettings"][0]["temperature"] == 37.5
    fake.own[5000]["servingSizes"] = [{"steps": sent}]
    back = await k.my_recipe(5000)
    assert back.servings[0].steps[0].device.temperature == 37.5 and back.servings[0].steps[1].device.weight == 12.5
    with pytest.raises(Exception):
        RecipeEdit(steps=[{"text": "x", "program": "cooking_eggs", "egg_size": "huge"}])


def test_oversized_bodies_are_413(cfg):
    save_session(cfg)
    k, fake, _, c = build(cfg)
    big = {"content-length": str(15 * 1024 * 1024), "content-type": "application/json"}
    r = c.post(f"{BASE}/my-recipes/4242/photo", content=b"{}", headers=big)
    assert r.status_code == 413 and r.json()["error"] == "That file is larger than 10 MB."
    small = {"content-length": str(2 * 1024 * 1024), "content-type": "application/json"}
    assert c.post(f"{BASE}/my-recipes", content=b"{}", headers=small).status_code == 413
    assert c.put(f"{BASE}/my-recipes/4242", content=b"{}", headers=small).status_code == 413
    # a real body over the limit (no trust in the header alone)
    huge = json.dumps({"name": "x" * (1024 * 1024 + 10)})
    assert c.post(f"{BASE}/my-recipes", content=huge, headers={"content-type": "application/json"}).status_code == 413
    assert not fake.proxy_calls and not fake.uploads
