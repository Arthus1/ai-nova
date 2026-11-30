import httpx
import pytest

from nova.kitchen import RecipeEdit, _recipe_to_put_payload
from nova.kitchenhttp import KitchenError, Pacer

from kitchen_fakes import fixture
from test_kitchen_account import BASE, build, save_session

OWN = "api/v3/auth/user/recipes/4242"


def calls(fake, method=None):
    return [(b["method"], b["endpoint"], b.get("payload")) for b, _ in fake.proxy_calls
            if method is None or b["method"] == method]


async def test_my_recipes_filters_statuses(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    page = await k.my_recipes()
    endpoint = calls(fake)[0][1]
    for s in ("draft", "pending", "private-publish", "publish", "rejected"):
        assert f"filters[status][]={s}" in endpoint
    assert "trash" not in endpoint
    assert [(c.id, c.name, c.status) for c in page.recipes] == [(4242, "Moja zupa", "draft"), (4243, "Szarlotka", "pending")]
    assert page.recipes[0].image.startswith("/api/kitchen/v1/img?u=") and page.recipes[1].complexity == "trudne"
    await k.my_recipes(["trash"], page=2)
    last = calls(fake)[-1][1]
    assert "filters[status][]=trash" in last and "filters[status][]=draft" not in last and "page=2" in last
    with pytest.raises(KitchenError) as e:
        await k.my_recipes(["bogus"])
    assert e.value.status == 400


async def test_my_recipe_detail_is_own(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    d = await k.my_recipe(4242)
    assert d.own and d.name == "Moja zupa" and d.status == "draft" and d.tips == "Podawaj z chlebem."
    s = d.servings[0]
    assert s.amount == 4 and s.unit == "porcje" and [st.title for st in s.steps] == ["Olej", "Mieszaj"]
    assert [i.name for i in s.ingredient_groups[0].ingredients] == ["olej", "marchew"]
    assert s.ingredient_groups[0].ingredients[0].ingredient_id is None and s.ingredient_groups[0].ingredients[1].ingredient_id == 321
    with pytest.raises(KitchenError) as e:
        await k.my_recipe(999)
    assert e.value.status == 404


async def test_edit_round_trip_keeps_untouched_fields(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    raw = fixture("proxy-my-recipe-4242.json")["data"]["recipe"]
    expected = _recipe_to_put_payload(raw)
    expected["title"] = "Nowa zupa"
    await k.edit_recipe(4242, RecipeEdit(name="Nowa zupa"))
    put = calls(fake, "PUT")[0]
    assert put[1] == OWN and put[2] == expected
    # spot-check the pgreda mapping itself
    assert expected["deviceTypeIds"] == [3] and expected["complexityId"] == 1 and expected["categoryIds"] == [230, 262]
    assert expected["thumbnail"] == {"portraitMediaId": None, "landscapeMediaId": 77,
                                     "portraitIsAiGenerated": False, "landscapeIsAiGenerated": False}
    assert expected["detailsImage"]["landscapeIsAiGenerated"] is True
    sv = expected["servingSizes"][0]
    assert sv["steps"][0]["mode"]["type"] == "scale" and "mode" not in sv["steps"][1]
    assert sv["ingredientGroups"][0]["ingredients"][0] == {"name": "olej", "amount": "10", "unit": "g", "order": 0}
    assert sv["ingredientGroups"][0]["ingredients"][1]["systemIngredientId"] == 321
    assert sv["ingredientGroups"][0]["ingredients"][1]["isOptional"] is True


async def test_edit_applies_changes(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    out = await k.edit_recipe(4242, RecipeEdit(
        description="Nowy opis", complexity=2, category_ids=[1, 2], duration_min=50, prep_min=15, servings=6,
        serving_unit="osoby", tips="Rada",
        ingredient_groups=[{"name": "Warzywa", "ingredients": [
            {"name": "cebula", "amount": "1", "unit": "szt.", "ingredient_id": 7}, {"name": "sól", "amount": "1", "unit": "łyżeczka"}]}],
        steps=[{"title": "Krok", "text": "Zrób."}], nutrients={"calories": 300, "fat": 5}))
    p = calls(fake, "PUT")[0][2]
    assert p["description"] == "Nowy opis" and p["complexityId"] == 2 and p["categoryIds"] == [1, 2]
    assert p["hintsAndTips"] == "Rada"
    sv = p["servingSizes"][0]
    assert (sv["readyInTime"], sv["preparationTime"], sv["amount"], sv["unit"]) == (50, 15, 6, "osoby")
    assert sv["steps"] == [{"title": "Krok", "description": "Zrób."}]
    assert sv["ingredientGroups"] == [{"name": "Warzywa", "isDefault": True, "order": 0, "ingredients": [
        {"name": "cebula", "amount": "1", "unit": "szt.", "order": 0, "systemIngredientId": 7},
        {"name": "sól", "amount": "1", "unit": "łyżeczka", "order": 1}]}]
    nut = {n["name"]: n for n in p["nutrients"]}
    assert nut["calories"]["amount"] == 300 and nut["fat"] == {"name": "fat", "amount": 5, "unit": "g"} and nut["protein"]["amount"] == 9
    assert out.own


async def test_edit_on_recipe_without_serving_creates_one(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    fake.own[4242]["servingSizes"] = []
    await k.edit_recipe(4242, RecipeEdit(servings=2))
    sv = calls(fake, "PUT")[0][2]["servingSizes"][0]
    assert sv["amount"] == 2 and sv["isDefault"] is True and sv["steps"] == []


async def test_delete_pending_goes_private_then_trash(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    fake.own[4242]["status"] = "pending"
    out = await k.delete(4242)
    assert [m for m, *_ in calls(fake)] == ["GET", "PATCH", "PATCH"]
    assert [p for m, e, p in calls(fake, "PATCH")] == [{"status": "private-publish"}, {"status": "trash"}]
    assert out["status"] == "trash" and out["previous_status"] == "pending" and out["deleted"] is True


async def test_delete_draft_is_one_patch(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    await k.delete(4242)
    assert [p for m, e, p in calls(fake, "PATCH")] == [{"status": "trash"}]


async def test_restore(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    fake.own[4242]["status"] = "trash"
    out = await k.restore(4242)
    assert [p for m, e, p in calls(fake, "PATCH")] == [{"status": "draft"}]
    assert out["status"] == "draft" and out["previous_status"] == "trash"


async def test_publish_private_and_public(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    a = await k.publish(4242, public=False)
    b = await k.publish(4242, public=True)
    assert [p for m, e, p in calls(fake, "PATCH")] == [{"status": "private-publish"}, {"status": "pending"}]
    assert a["visibility"] == "private" and b["visibility"] == "public" and b["in_review"] is True


async def test_incomplete_publish_is_a_clear_error(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    orig = fake._own

    def refuse(body, endpoint, method):
        if method == "PATCH":
            return httpx.Response(400, json={"code": 40004, "message": "recipe data is not complete - thumbnail"})
        return orig(body, endpoint, method)
    fake._own = refuse
    with pytest.raises(KitchenError) as e:
        await k.publish(4242, public=True)
    assert "not complete - thumbnail" in e.value.message and "cover photo" in e.value.message


async def test_write_invalidates_cached_recipe(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    k.cache.put("recipe:v2:pl-PL:4242", {"x": 1})
    k.cache.put("recipe:v2:pl-PL:9", {"x": 1})
    await k.edit_recipe(4242, RecipeEdit(name="X"))
    assert k.cache.get("recipe:v2:pl-PL:4242", 1e9) is None and k.cache.get("recipe:v2:pl-PL:9", 1e9) == {"x": 1}
    for op in (lambda: k.delete(4242), lambda: k.restore(4242), lambda: k.publish(4242, True)):
        k.cache.put("recipe:v2:pl-PL:4242", {"x": 1})
        await op()
        assert k.cache.get("recipe:v2:pl-PL:4242", 1e9) is None


async def test_writes_use_write_pacing(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    seen = []

    class Rec(Pacer):
        def slot(self, write):
            seen.append(write)
            return super().slot(write)
    k.pacer = Rec(0, 0)
    await k.edit_recipe(4242, RecipeEdit(name="X"))
    assert seen == [False, True, False]  # GET raw, PUT, GET result
    seen.clear()
    await k.publish(4242, False)
    assert seen == [False, True]


async def test_public_409_falls_back_to_own_recipe_only_with_session(cfg):
    k, fake, _, _ = build(cfg)
    fake.override[("GET", "/api/v2/recipes/4242")] = httpx.Response(409, json={"code": 40900, "message": "not published"})
    with pytest.raises(KitchenError) as e:  # no saved session: keep the 409
        await k.recipe(4242)
    assert e.value.status == 409 and e.value.message == "This recipe is not published."
    save_session(cfg)
    d = await k.recipe(4242)
    assert d.own and d.name == "Moja zupa"
    fake.override[("GET", "/api/v2/recipes/999")] = httpx.Response(409, json={"code": 40900, "message": "nope"})
    with pytest.raises(KitchenError) as e:  # not mine either
        await k.recipe(999)
    assert e.value.status == 409


def test_routes(cfg):
    save_session(cfg)
    k, fake, _, client = build(cfg)
    r = client.get(f"{BASE}/my-recipes", params=[("status", "draft"), ("status", "trash")])
    assert r.status_code == 200 and r.json()["recipes"][0]["id"] == 4242
    assert "filters[status][]=trash" in calls(fake)[0][1]
    assert client.get(f"{BASE}/my-recipes/4242").json()["own"] is True
    assert client.put(f"{BASE}/my-recipes/4242", json={"name": "Z"}).json()["own"] is True
    assert client.put(f"{BASE}/my-recipes/4242", json={"servings": "lots"}).status_code == 422
    assert client.post(f"{BASE}/my-recipes/4242/publish", json={"public": False}).json()["status"] == "private-publish"
    assert client.post(f"{BASE}/my-recipes/4242/delete").json()["status"] == "trash"
    assert client.post(f"{BASE}/my-recipes/4242/restore").json()["status"] == "draft"
    assert client.get(f"{BASE}/my-recipes/999").status_code == 404


def test_routes_login_needed(cfg):
    k, fake, _, client = build(cfg)
    r = client.get(f"{BASE}/my-recipes")
    assert r.status_code == 403 and r.json()["kitchen"] == "login_needed"


async def test_edit_keeps_tips_unless_changed(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    await k.edit_recipe(4242, RecipeEdit(name="X"))
    assert calls(fake, "PUT")[0][2]["hintsAndTips"] == "<p>Podawaj z chlebem.</p>"
    await k.edit_recipe(4242, RecipeEdit(tips="Nowa rada"))
    assert calls(fake, "PUT")[1][2]["hintsAndTips"] == "Nowa rada"
    fake.own[4242]["hintsAndTips"] = None
    await k.edit_recipe(4242, RecipeEdit(name="Y"))
    assert "hintsAndTips" not in calls(fake, "PUT")[2][2]


async def test_edit_ingredient_optional_default_name_and_zero_amount(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    await k.edit_recipe(4242, RecipeEdit(ingredient_groups=[
        {"ingredients": [{"name": "pieprz", "amount": 0, "optional": True}, {"name": "sól"}]},
        {"name": "", "ingredients": [{"name": "woda", "amount": 1.5, "unit": "l"}]}]))
    g = calls(fake, "PUT")[0][2]["servingSizes"][0]["ingredientGroups"]
    assert [x["name"] for x in g] == ["Składniki ogólne", "Składniki ogólne"]
    assert g[0]["ingredients"][0] == {"name": "pieprz", "amount": "0", "unit": "", "order": 0, "isOptional": True}
    assert g[0]["ingredients"][1]["amount"] == "" and "isOptional" not in g[0]["ingredients"][1]
    assert g[1]["isDefault"] is False


async def test_empty_edit_is_400_and_sends_nothing(cfg):
    save_session(cfg)
    k, fake, _, client = build(cfg)
    with pytest.raises(KitchenError) as e:
        await k.edit_recipe(4242, RecipeEdit())
    assert e.value.status == 400 and e.value.message == "Nothing to change." and not fake.proxy_calls
    assert client.put(f"{BASE}/my-recipes/4242", json={"bogus": 1}).status_code == 422


async def test_fallback_propagates_non_404_own_errors(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    fake.override[("GET", "/api/v2/recipes/4242")] = httpx.Response(409, json={"code": 40900, "message": "x"})
    fake.override[("POST", "/proxy-api")] = httpx.Response(429, json={"code": 42900, "message": "slow"})
    with pytest.raises(KitchenError) as e:
        await k.recipe(4242)
    assert e.value.status == 429


async def test_own_detail_markdown_uses_serving_durations(cfg):
    save_session(cfg)
    k, *_ = build(cfg)
    assert "40 min" in (await k.my_recipe(4242)).markdown


EGG = {"type": "cooking_eggs", "modeSetting": {"size": "large", "texture": "hard"},
       "deviceSettings": [{"order": 0, "time": 1080}]}
RAMP = {"type": "ramp", "modeSetting": None, "temperature": 0,
        "deviceSettings": [{"order": 0, "speed": 4, "time": 10, "temperature": 0},
                           {"order": 1, "speed": 5, "time": 20, "temperature": 0}]}


def with_special_steps(fake):
    fake.own[4242]["servingSizes"][0]["steps"] = [
        {"title": "Jajka", "description": "Gotuj jajka.", "mode": EGG},
        {"title": "Rampa", "description": "Miksuj.", "mode": RAMP},
        {"title": "Podaj", "description": "Podaj."},
    ]


async def test_keep_steps_are_copied_verbatim(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    with_special_steps(fake)
    await k.edit_recipe(4242, RecipeEdit(steps=[{"keep": 0}, {"keep": 1}, {"keep": 2, "text": "Podaj ciepłe."}]))
    steps = calls(fake, "PUT")[0][2]["servingSizes"][0]["steps"]
    assert steps[0] == {"title": "Jajka", "description": "Gotuj jajka.", "mode": EGG}
    assert steps[1] == {"title": "Rampa", "description": "Miksuj.", "mode": RAMP}
    assert steps[2] == {"title": "Podaj", "description": "Podaj ciepłe."}


async def test_keep_follows_the_order_of_the_edit_and_mixes_with_new_steps(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    with_special_steps(fake)
    await k.edit_recipe(4242, RecipeEdit(steps=[
        {"keep": 2}, {"text": "Nowy", "program": "roasting", "temperature_celsius": 120, "time_seconds": 60},
        {"keep": 1, "title": "Rampa 2"}]))
    steps = calls(fake, "PUT")[0][2]["servingSizes"][0]["steps"]
    assert steps[0]["title"] == "Podaj" and steps[1]["title"] and steps[2]["title"] == "Rampa 2"
    assert steps[1]["mode"]["type"] == "roasting" and steps[2]["mode"] == RAMP and steps[2]["description"] == "Miksuj."


async def test_keep_out_of_range_is_400(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    with pytest.raises(KitchenError) as e:
        await k.edit_recipe(4242, RecipeEdit(steps=[{"keep": 5}]))
    assert e.value.status == 400 and not calls(fake, "PUT")


def test_keep_cannot_come_with_program_fields():
    with pytest.raises(ValueError):
        RecipeEdit(steps=[{"keep": 0, "program": "roasting"}])
    with pytest.raises(ValueError):
        RecipeEdit(steps=[{"keep": 0, "temperature_celsius": 50}])


async def test_own_detail_exposes_the_whole_device_and_optional(cfg):
    save_session(cfg)
    k, fake, _, _ = build(cfg)
    with_special_steps(fake)
    d = await k.my_recipe(4242)
    egg, ramp = d.servings[0].steps[0].device, d.servings[0].steps[1].device
    assert (egg.egg_size, egg.egg_texture, egg.time_s) == ("large", "hard", 1080)
    assert [(r.speed, r.time_s) for r in ramp.ramp] == [(4, 10), (5, 20)]
    ings = d.servings[0].ingredient_groups[0].ingredients
    assert [i.optional for i in ings] == [False, True]
    assert d.category_ids == [230, 262]
