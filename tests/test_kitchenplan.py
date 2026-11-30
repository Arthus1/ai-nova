import json
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from nova.kitchen import Ingredient, IngredientGroup, RecipeDetail, Serving
from nova.kitchenplan import (format_parts, stem_word, unit_label, normalise_name, normalise_unit, plan_add, plan_clear, plan_list, remerge_existing,
                              remerge_once, scale, shopping_add_item, shopping_clear_all, shopping_add_recipe, shopping_list,
                              shopping_set_checked)
from nova.store import open_db

from kitchen_fakes import FakeTecpal
from test_kitchenapi import make

API = "/api/kitchen/v1"


def groups(*items):
    return [IngredientGroup(ingredients=[Ingredient(name=i[0], amount=i[1], unit=i[2],
                                                    ingredient_id=i[3] if len(i) > 3 else None) for i in items])]


def recipe(rid, *items, amount=2):
    return RecipeDetail(id=rid, name=f"R{rid}", default_serving_id=1,
                        servings=[Serving(id=1, amount=amount, unit="portions", ingredient_groups=groups(*items),
                                          steps=[])])


@pytest.fixture
def db(tmp_path):
    return open_db(tmp_path / "plan.db")


def test_scale_numeric_and_text_amounts():
    out = scale(groups(("Flour", "10", "g"), ("Milk", "0,5", "l"), ("Sugar", "1 1/2", "g"), ("Salt", "szczypta", None),
                       ("Eggs", "2-3", None)), 1, 2)
    assert out == [("Flour", 20.0, "g", None), ("Milk", 1.0, "l", None), ("Sugar", 3.0, "g", None),
                   ("Salt", None, "", None), ("Eggs", None, "", None)]
    assert scale(groups(("A", "1/2", "g", 7)), 0, 4) == [("A", 0.5, "g", 7)]  # no base amount: factor 1


def test_merge_same_name_and_unit(db):
    shopping_add_recipe(db, recipe(1, ("Cebula", "100", "g")), None, 2)
    shopping_add_recipe(db, recipe(2, ("cebula", "50", "G")), None, 2)
    shopping_add_recipe(db, recipe(2, ("cebula", "50", "g")), None, 2)
    (line,) = shopping_list(db)
    assert line["amount"] == 200 and line["sources"] == [1, 2]


def test_litres_and_millilitres_merge(db):
    shopping_add_recipe(db, recipe(1, ("Mleko", "1", "l"), ("Mleko", "200", "ml")), None, 2)
    assert [(i["amount"], i["unit"]) for i in shopping_list(db)] == [(1200, "ml")]


def test_checked_lines_not_merged_into(db):
    shopping_add_recipe(db, recipe(1, ("Cebula", "100", "g")), None, 2)
    shopping_set_checked(db, shopping_list(db)[0]["id"], True)
    shopping_add_recipe(db, recipe(2, ("Cebula", "50", "g")), None, 2)
    assert sorted((i["amount"], i["checked"]) for i in shopping_list(db)) == [(50, False), (100, True)]


def test_serving_scaling_and_unscalable_lines_stay_separate(db):
    r = recipe(1, ("Rice", "100", "g"), ("Salt", "szczypta", None), amount=2)
    shopping_add_recipe(db, r, None, 6)
    shopping_add_recipe(db, r, 1, 2)
    assert [i["amount"] for i in shopping_list(db) if i["item"] == "Rice"] == [400]
    salt = [i for i in shopping_list(db) if i["item"] == "Salt"]
    assert [i["parts"] for i in salt] == [[{"amount": None, "unit": ""}]] and salt[0]["display"] == "do smaku"


def test_plan_week_window(db):
    mon = date(2026, 11, 23)
    plan_add(db, mon, "dinner", 1, "A", None, 2)
    plan_add(db, mon, "breakfast", 2, "B", "/img", 1)
    plan_add(db, mon + timedelta(days=6), "lunch", 3, "C", None, 4)
    plan_add(db, mon + timedelta(days=7), "lunch", 4, "D", None, 4)
    week = plan_list(db, mon)
    assert [e["name"] for e in week] == ["B", "A", "C"]
    assert [e["name"] for e in plan_list(db, mon, 8)] == ["B", "A", "C", "D"]


@pytest.fixture
def client(cfg):
    with make(cfg, FakeTecpal()) as c:
        yield c


def test_plan_routes(client):
    ok = client.post(f"{API}/plan", json={"day": "2026-11-24", "slot": "dinner", "recipe_id": 1905799, "servings": 4})
    assert ok.status_code == 201 and ok.json()["name"] == "Zupa leczo"
    week = client.get(f"{API}/plan", params={"start": "2026-11-23"}).json()
    assert [e["id"] for e in week["entries"]] == [ok.json()["id"]]
    assert client.get(f"{API}/plan").status_code == 200
    assert client.get(f"{API}/plan", params={"days": 0}).status_code == 400
    assert client.get(f"{API}/plan", params={"days": 32}).status_code == 400
    assert client.get(f"{API}/plan", params={"start": "nope"}).status_code == 400
    assert client.delete(f"{API}/plan/{ok.json()['id']}").status_code == 200
    assert client.delete(f"{API}/plan/{ok.json()['id']}").status_code == 404


def test_bad_slot_400(client):
    r = client.post(f"{API}/plan", json={"day": "2026-11-24", "slot": "brunch", "recipe_id": 1905799, "servings": 2})
    assert r.status_code == 400 and "slot" in r.json()["error"]
    bad_day = client.post(f"{API}/plan", json={"day": "24.11", "slot": "lunch", "recipe_id": 1905799})
    assert bad_day.status_code == 400
    assert client.post(f"{API}/plan", json={"day": "2026-11-24", "slot": "lunch", "recipe_id": 5}).status_code == 404


def test_shopping_routes(client):
    first = client.post(f"{API}/shopping/from-recipe", json={"recipe_id": 1905799, "servings": 4})
    assert first.status_code == 200 and first.json()["items"]
    count = len(client.get(f"{API}/shopping").json()["items"])
    client.post(f"{API}/shopping/from-recipe", json={"recipe_id": 1905799, "servings": 4})
    items = client.get(f"{API}/shopping").json()["items"]
    assert any(i["sources"] == [1905799] for i in items) and len(items) <= count * 2
    mine = client.post(f"{API}/shopping", json={"item": "Bread", "amount": 1, "unit": "pc"}).json()
    assert client.put(f"{API}/shopping/{mine['id']}", json={"checked": True}).json()["checked"] is True
    assert client.post(f"{API}/shopping/clear-checked", json={}).json() == {"removed": 1}
    assert client.delete(f"{API}/shopping/{mine['id']}").status_code == 404
    assert client.put(f"{API}/shopping/999", json={"checked": True}).status_code == 404
    assert client.post(f"{API}/shopping", json={"item": " "}).status_code == 400
    assert client.post(f"{API}/shopping/from-recipe", json={"recipe_id": 1905799, "servings": 0}).status_code == 422
    gone = client.delete(f"{API}/shopping/{items[0]['id']}")
    assert gone.status_code == 200


def test_non_finite_and_negative_amounts_are_rejected(client):
    for body in ('{"item": "X", "amount": 1e999}', '{"item": "X", "amount": -1}', '{"item": "X", "amount": NaN}'):
        r = client.post(f"{API}/shopping", content=body, headers={"content-type": "application/json"})
        assert r.status_code == 422, body
    r = client.post(f"{API}/shopping/from-recipe", content='{"recipe_id": 1905799, "servings": 1e999}',
                    headers={"content-type": "application/json"})
    assert r.status_code == 422
    for n in (0, -2, 100):
        assert client.post(f"{API}/shopping/from-recipe", json={"recipe_id": 1905799, "servings": n}).status_code == 422
    ok = client.get(f"{API}/shopping")
    assert ok.status_code == 200 and ok.json() == {"items": []}


def test_nameless_ingredients_are_skipped(db):
    shopping_add_recipe(db, recipe(1, ("", "1", "g"), ("  ", "1", "g"), ("Salt", "1", "g")), None, 2)
    assert [i["item"] for i in shopping_list(db)] == ["Salt"]


def test_default_start_is_this_monday(client, monkeypatch):
    from nova import kitchenapi
    monkeypatch.setattr(kitchenapi, "_today", lambda: date(2026, 11, 26))  # a Thursday
    assert client.get(f"{API}/plan").json()["start"] == "2026-11-23"
    monkeypatch.setattr(kitchenapi, "_today", lambda: date(2027, 1, 1))  # a Friday, week starts in 2026
    assert client.get(f"{API}/plan").json()["start"] == "2026-12-28"


def test_week_window_across_the_year_boundary(db):
    plan_add(db, date(2026, 12, 31), "lunch", 1, "A", None, 2)
    plan_add(db, date(2027, 1, 3), "lunch", 2, "B", None, 2)
    plan_add(db, date(2027, 1, 4), "lunch", 3, "C", None, 2)
    assert [e["name"] for e in plan_list(db, date(2026, 12, 28))] == ["A", "B"]


def test_shopping_from_official_recipe_adds_named_lines(client):
    r = client.post(f"{API}/shopping/from-recipe", json={"recipe_id": 277714, "servings": 4})
    assert r.status_code == 200
    assert "makaron penne (rurki)" in [i["item"] for i in r.json()["items"]]


def test_shopping_from_recipe_with_nothing_readable_is_422(cfg):
    import httpx
    from kitchen_fakes import fixture
    fake = FakeTecpal()
    body = fixture("recipe-277714-nameless.json")
    for ing in body["data"]["recipe"]["servingSizes"][0]["ingredients"]:
        ing["ingredientCategory"] = None
    fake.override[("GET", "/api/v2/recipes/277714")] = httpx.Response(200, json=body)
    with make(cfg, fake) as client:
        r = client.post(f"{API}/shopping/from-recipe", json={"recipe_id": 277714, "servings": 4})
        assert r.status_code == 422
        assert r.json() == {"error": "This recipe has no ingredients NOVA can read; nothing was added."}
        assert client.get(f"{API}/shopping").json() == {"items": []}


def test_shopping_clear_all_removes_checked_and_unchecked(db):
    a = shopping_add_item(db, "Bread", 1, "pc")
    shopping_add_item(db, "Milk", 1, "l")
    shopping_set_checked(db, a["id"], True)
    assert shopping_clear_all(db) == 2
    assert shopping_list(db) == []
    assert shopping_clear_all(db) == 0


def test_plan_clear_only_touches_the_window(db):
    mon = date(2026, 11, 23)
    plan_add(db, mon - timedelta(days=1), "dinner", 1, "before", None, 2)
    plan_add(db, mon, "dinner", 2, "first", None, 2)
    plan_add(db, mon + timedelta(days=6), "lunch", 3, "last", None, 2)
    plan_add(db, mon + timedelta(days=7), "lunch", 4, "after", None, 2)
    assert plan_clear(db, mon) == 2
    left = plan_list(db, mon - timedelta(days=1), 10)
    assert [e["name"] for e in left] == ["before", "after"]
    assert plan_clear(db, mon) == 0


def test_clear_routes_remove_and_never_call_upstream(cfg):
    fake = FakeTecpal()
    with make(cfg, fake) as c:
        for day in ("2026-11-22", "2026-11-23", "2026-11-29", "2026-11-30"):
            assert c.post(f"{API}/plan", json={"day": day, "slot": "dinner", "recipe_id": 1905799}).status_code == 201
        before = len(fake.calls)
        r = c.delete(f"{API}/plan", params={"start": "2026-11-23", "days": 7})
        assert r.status_code == 200 and r.json() == {"removed": 2}
        kept = c.get(f"{API}/plan", params={"start": "2026-11-22", "days": 10}).json()["entries"]
        assert [e["day"] for e in kept] == ["2026-11-22", "2026-11-30"]
        for _ in range(2):
            c.post(f"{API}/shopping", json={"item": "Bread"})
        first = c.get(f"{API}/shopping").json()["items"][0]["id"]
        c.put(f"{API}/shopping/{first}", json={"checked": True})
        assert c.delete(f"{API}/shopping").json() == {"removed": 1}  # the two Breads are one line
        assert c.get(f"{API}/shopping").json()["items"] == []
        assert c.delete(f"{API}/shopping").json() == {"removed": 0}
        assert len(fake.calls) == before  # no request went upstream for the clears


def test_plan_clear_validates_like_the_read(client):
    for params in ({}, {"start": "nope"}, {"start": "2026-11-23", "days": 0}, {"start": "2026-11-23", "days": 32}):
        r = client.delete(f"{API}/plan", params=params)
        assert r.status_code == 400 and "error" in r.json(), params


# --- merging the same ingredient across recipes and units ---

@pytest.mark.parametrize("raw, want", [
    ("imbir", "imbir"), ("imbiru", "imbir"), ("czosnek", "czosnk"), ("czosnku", "czosnk"),
    ("2 Ząbki czosnku (duże)", "czosnk"), ("mielona kolendra", "kolendr mielon"), ("Sól", "sól"),
    ("sól do przyprawienia", "sól"), ("dynia  zwyczajna", "dyni"), ("tofu, naturalne", "tofu"),
    ("(opcjonalnie)", "(opcjonalnie)"),  # nothing left: the raw name, lowercased
    ("  (Do Dekoracji) ", "(do dekoracji)"), ("świeży", "świeży"),
])
def test_normalise_name(raw, want):
    assert normalise_name(raw) == want


@pytest.mark.parametrize("a, b", [
    # the owner's live leftovers
    ("imbir", "imbiru"), ("imbir", "5 cm imbiru"), ("imbir", "imbir świeży"), ("imbiru", "Imbir, świeży"),
    ("czosnek", "ząbki czosnku"), ("czosnek", "3 ząbków czosnku"), ("ząbek czosnku", "ząbki czosnku"),
    ("sól", "sól do przyprawienia"), ("sól", "Sól do smaku"), ("tofu", "tofu, naturalne"),
    ("bulion warzywny, przyrządzony", "ciepły bulion warzywny"), ("dynia  zwyczajna", "dynia"),
    ("mielona kolendra", "kolendra mielona"),
    # earlier cases
    ("Mąka pszenna (typ 550)", "mąka pszenna"), ("1 cebula", "cebula"), ("½ cebuli", "cebula"),
    ("0,5 papryki", "papryka"), ("1 ½ szklanki mleka", "szklanka mleka"), ("cebula, posiekana", "cebula"),
    ("cebula, drobno pokrojona", "cebula"), ("szpinak, rozmrożony", "szpinak"),
    ("  Olej   rzepakowy ", "olej rzepakowy"), ("duża marchew, obrana, starta", "marchwi"),
    ("2 plastry boczku", "boczek"), ("kawałek imbiru", "imbir"),
])
def test_same_ingredient_same_key(a, b):
    assert normalise_name(a) == normalise_name(b)


@pytest.mark.parametrize("a, b", [
    ("kumin", "kumin, mielony"), ("czosnek", "czosnek, mielony"), ("kolendra świeża", "mielona kolendra"),
    ("kolendra świeża", "kolendra w ziarnach"), ("mielona kolendra", "kolendra w ziarnach"),
    ("cebula", "cebula czerwona"), ("cebula", "cebula dymka"), ("cebula czerwona", "cebula dymka"),
    ("chili mielone", "chili płatki"), ("sos sojowy", "sos sojowy, ciemny"), ("tofu, naturalne", "tofu, wędzone"),
    ("tofu", "tofu, wędzone"), ("kumin", "kminek"), ("papryka", "papryka wędzona"),
    ("śliwki", "śliwki suszone"), ("groszek", "groszek mrożony"), ("sos sojowy, jasny", "sos sojowy, ciemny"),
])
def test_product_variants_stay_different(a, b):
    assert normalise_name(a) != normalise_name(b)


@pytest.mark.parametrize("a, b", [("imbir", "imbiru"), ("czosnek", "czosnku"), ("cebula", "cebuli"),
                                  ("papryka", "papryki"), ("kminek", "kminku"), ("masło", "masła"),
                                  ("mleko", "mleka"), ("jajko", "jajka")])
def test_stem_pairs(a, b):
    assert stem_word(a) == stem_word(b)


def test_stems_do_not_collide_by_accident():
    assert stem_word("kumin") != stem_word("kminek")
    assert stem_word("oleju") == "olej"  # an inflected stem keeps its "e"
    assert [stem_word(w) for w in ("sól", "tofu", "czosnek", "ziarnach", "mąka")] == [
        "sól", "tofu", "czosnk", "ziarn", "mąka"]  # short words stay whole


@pytest.mark.parametrize("name, unit, amount, want", [
    ("ząbki czosnku", "szt", 3, [{"amount": 3, "unit": "ząbek"}]),
    ("3 ząbków czosnku", "", 3, [{"amount": 3, "unit": "ząbek"}]),
    ("ząbki czosnku", "g", 10, [{"amount": 10, "unit": "g"}]),
    ("ząbki czosnku", "", None, [{"amount": None, "unit": ""}]),  # unknown amounts carry no unit
    ("2 plastry boczku", "", 2, [{"amount": 2, "unit": "plaster"}]),
    ("kawałek imbiru", "szt", 1, [{"amount": 1, "unit": "kawałek"}]),
    ("garść szpinaku", "", 1, [{"amount": 1, "unit": "garść"}]),
    ("szczypta soli", "", 1, [{"amount": 1, "unit": "szczypta"}]),
])
def test_leading_count_noun_becomes_the_unit(db, name, unit, amount, want):
    assert shopping_add_item(db, name, amount, unit)["parts"] == want


def test_cloves_and_plain_garlic_are_one_line(db):
    shopping_add_item(db, "czosnek")
    line = shopping_add_item(db, "ząbki czosnku", 3, "szt")
    assert (line["item"], line["display"], len(shopping_list(db))) == ("czosnek", "3 ząbki + do smaku", 1)


@pytest.mark.parametrize("unit, amount, want", [
    ("łyżeczka", 1, ("łyżeczka", 1)), ("łyżeczki", 1.67, ("łyżeczka", 1.67)), ("łyżeczek", 5, ("łyżeczka", 5)),
    ("łyżka", 1, ("łyżka", 1)), ("Łyżki", 1.8, ("łyżka", 1.8)), ("łyżek", 6, ("łyżka", 6)),
    ("szczypta", None, ("szczypta", None)), ("szczypty", 2, ("szczypta", 2)), ("szczypt", 5, ("szczypta", 5)),
    ("ząbek", 1, ("ząbek", 1)), ("ząbki", 2, ("ząbek", 2)), ("ząbków", 5, ("ząbek", 5)),
    ("sztuka", 1, ("szt", 1)), ("sztuki", 2, ("szt", 2)), ("sztuk", 5, ("szt", 5)), ("szt.", 3, ("szt", 3)),
    ("szt", 3, ("szt", 3)), ("", 0.33, ("szt", 0.33)), ("", None, ("", None)), (None, None, ("", None)),
    ("garść", 1, ("garść", 1)), ("garści", 2, ("garść", 2)),
    ("opakowanie", 1, ("op.", 1)), ("opakowania", 2, ("op.", 2)), ("op.", 1, ("op.", 1)),
    ("kg", 0.3, ("g", 300)), ("l", 1.5, ("ml", 1500)), ("dag", 5, ("g", 50)), ("kg", None, ("g", None)),
    (" G ", 15, ("g", 15)), ("szklanka", 1, ("szklanka", 1)),
])
def test_normalise_unit(unit, amount, want):
    assert normalise_unit(unit, amount) == want


def test_merge_across_unit_word_forms(db):
    shopping_add_recipe(db, recipe(1, ("sól", "1.67", "łyżeczki")), None, 2)
    shopping_add_recipe(db, recipe(2, ("sól", "1.17", "łyżeczka")), None, 2)
    (line,) = shopping_list(db)
    assert line["parts"] == [{"amount": 2.84, "unit": "łyżeczka"}]
    assert (line["amount"], line["unit"], line["sources"], line["display"]) == (2.84, "łyżeczka", [1, 2], "2,84 łyżeczki")


def test_kilograms_and_grams_merge(db):
    shopping_add_recipe(db, recipe(1, ("mąka", "0.5", "kg")), None, 2)
    shopping_add_recipe(db, recipe(2, ("Mąka", "250", "g")), None, 2)
    (line,) = shopping_list(db)
    assert line["parts"] == [{"amount": 750, "unit": "g"}] and line["display"] == "750 g"


def test_grams_and_spoons_make_one_line_with_two_parts(db):
    shopping_add_recipe(db, recipe(1, ("olej rzepakowy", "6.67", "g")), None, 2)
    shopping_add_recipe(db, recipe(2, ("olej rzepakowy", "1.8", "łyżki")), None, 2)
    shopping_add_recipe(db, recipe(3, ("Olej rzepakowy", "0.2", "łyżka")), None, 2)
    (line,) = shopping_list(db)
    assert line["parts"] == [{"amount": 6.67, "unit": "g"}, {"amount": 2.0, "unit": "łyżka"}]
    assert line["display"] == "6,67 g + 2 łyżki" and line["sources"] == [1, 2, 3]
    assert (line["amount"], line["unit"], line["item"]) == (6.67, "g", "olej rzepakowy")


def test_lemon_juice_grams_and_pieces(db):
    shopping_add_recipe(db, recipe(1, ("sok z cytryny", "15", "g")), None, 2)
    shopping_add_recipe(db, recipe(2, ("sok z cytryny", "0.33", None)), None, 2)
    (line,) = shopping_list(db)
    assert line["display"] == "15 g + 0,33 szt."


def test_unknown_amounts_are_one_to_taste_part(db):
    shopping_add_recipe(db, recipe(1, ("sól", "szczypta", "szczypta")), None, 2)
    shopping_add_recipe(db, recipe(2, ("sól", "1", "szczypty")), None, 2)
    shopping_add_recipe(db, recipe(3, ("sól", None, "łyżeczka")), None, 2)
    shopping_add_recipe(db, recipe(4, ("sól", None, None)), None, 2)
    (line,) = shopping_list(db)
    assert line["parts"] == [{"amount": None, "unit": ""}, {"amount": 1, "unit": "szczypta"}]
    assert line["display"] == "1 szczypta + do smaku"


def test_id_keyed_merge_even_when_names_differ(db):
    shopping_add_recipe(db, recipe(1, ("czosnek", "2", "ząbki", 55)), None, 2)
    shopping_add_recipe(db, recipe(2, ("2 ząbki czosnku, posiekane", "1", "ząbek", 55)), None, 2)
    shopping_add_recipe(db, recipe(3, ("czosnek, mielony", "1", "łyżeczka", 56)), None, 2)
    lines = shopping_list(db)
    assert [(i["item"], i["display"], i["sources"]) for i in lines] == [("czosnek", "3 ząbki", [1, 2]),
                                                                       ("czosnek, mielony", "1 łyżeczka", [3])]


def test_name_variants_merge_and_keep_the_first_name(db):
    shopping_add_recipe(db, recipe(1, ("Mąka pszenna (typ 550)", "100", "g"), ("1 cebula", "1", None),
                                   ("2 ząbki czosnku", "2", "ząbki")), None, 2)
    shopping_add_recipe(db, recipe(2, ("mąka pszenna", "50", "g"), ("cebula", "2", "szt"),
                                   ("ząbki czosnku", "1", "ząbek")), None, 2)
    assert [(i["item"], i["display"]) for i in shopping_list(db)] == [
        ("Mąka pszenna (typ 550)", "150 g"), ("cebula", "3 szt."), ("ząbki czosnku", "3 ząbki")]


def test_product_variants_stay_separate_lines(db):
    pairs = [("tofu, naturalne", "tofu, wędzone"), ("kumin, mielony", "kumin"), ("czosnek, mielony", "czosnek"),
             ("sos sojowy, ciemny", "sos sojowy")]
    for a, b in pairs:
        shopping_add_recipe(db, recipe(1, (a, "1", "g")), None, 2)
        shopping_add_recipe(db, recipe(2, (b, "1", "g")), None, 2)
    assert len(shopping_list(db)) == 8


def test_checked_line_is_not_merged_into_and_a_new_line_opens(db):
    shopping_add_recipe(db, recipe(1, ("sól", "1", "łyżeczka")), None, 2)
    shopping_set_checked(db, shopping_list(db)[0]["id"], True)
    shopping_add_recipe(db, recipe(2, ("Sól", "2", "łyżeczki")), None, 2)
    shopping_add_recipe(db, recipe(3, ("sól", "1", "łyżeczek")), None, 2)
    lines = shopping_list(db)
    assert [(i["display"], i["checked"]) for i in lines] == [("3 łyżeczki", False), ("1 łyżeczka", True)]


def test_manual_add_goes_through_the_same_merge(db):
    shopping_add_recipe(db, recipe(1, ("cebula", "1", None)), None, 2)
    line = shopping_add_item(db, "2 Cebula", 0.5, "kg")
    assert line["display"] == "1 szt. + 500 g" and line["sources"] == [1] and line["item"] == "cebula"
    assert len(shopping_list(db)) == 1


@pytest.mark.parametrize("parts, want", [
    ([], ""), ([{"amount": None, "unit": ""}], "do smaku"), ([{"amount": 2.0, "unit": "łyżka"}, {"amount": 30, "unit": "g"}],
                                                   "2 łyżki + 30 g"),
    ([{"amount": 0.5, "unit": "szt"}], "0,5 szt."), ([{"amount": 1.25, "unit": "ml"}], "1,25 ml"),
    ([{"amount": None, "unit": ""}, {"amount": 2, "unit": "g"}], "2 g + do smaku"), ([{"amount": 3, "unit": ""}], "3"),
])
def test_format_parts(parts, want):
    assert format_parts(parts) == want


# rows shaped like the live list before V9 (no name_key, parts '[]')
LIVE_SHAPES = [
    ("sól", 1.67, "łyżeczki", [1]), ("sól", 1.17, "łyżeczka", [2]),
    ("pieprz", 1, "szczypta", [1]), ("pieprz", 2, "szczypty", [2]),
    ("oliwa", 1, "łyżka", [1]), ("oliwa", 2, "łyżki", [3]),
    ("olej rzepakowy", 6.67, "g", [1]), ("olej rzepakowy", 1.8, "łyżki", [2]),
    ("sok z cytryny", 15, "g", [2]), ("sok z cytryny", 0.33, "", [3]),
    ("mąka pszenna (typ 550)", 100, "g", [1]), ("mąka pszenna", 50, "g", [3]),
    ("1 cebula", 1, "", [1]), ("cebula", 2, "", [2]),
    ("2 ząbki czosnku", 2, "ząbki", [1]), ("ząbki czosnku", 1, "ząbek", [3]),
    ("tofu, naturalne", 200, "g", [1]), ("tofu, wędzone", 180, "g", [2]),
    ("kumin, mielony", 1, "łyżeczka", [1]), ("kumin", 1, "łyżeczka", [2]),
    ("czosnek, mielony", 0.5, "łyżeczki", [1]), ("czosnek", 1, "szt", [2]),
    ("sos sojowy, ciemny", 1, "łyżka", [1]), ("sos sojowy", 2, "łyżki", [2]),
    ("bazylia", None, "", [1]), ("bazylia", None, "", [2]),
]


def seed(db, rows=LIVE_SHAPES, checked=()):
    for item, amount, unit, sources in rows:
        db.execute("INSERT INTO kitchen_shopping(item, amount, unit, sources, checked) VALUES (?,?,?,?,?)",
                   (item, amount, unit, json.dumps(sources), int(item in checked)))
    db.commit()


def test_remerge_existing_on_the_live_shapes(db):
    seed(db)
    db.execute("INSERT INTO kitchen_shopping(item, amount, unit, sources, checked) VALUES ('sól', 5, 'g', '[9]', 1)")
    db.commit()
    assert remerge_existing(db) == (26, 16)
    got = {(i["item"], i["display"], tuple(i["sources"]), i["checked"]) for i in shopping_list(db)}
    assert got == {
        ("sól", "2,84 łyżeczki", (1, 2), False), ("pieprz", "3 szczypty", (1, 2), False),
        ("oliwa", "3 łyżki", (1, 3), False), ("olej rzepakowy", "6,67 g + 1,8 łyżki", (1, 2), False),
        ("sok z cytryny", "15 g + 0,33 szt.", (2, 3), False), ("mąka pszenna (typ 550)", "150 g", (1, 3), False),
        ("cebula", "3 szt.", (1, 2), False), ("ząbki czosnku", "3 ząbki + 1 szt.", (1, 3, 2), False),
        ("tofu, naturalne", "200 g", (1,), False), ("tofu, wędzone", "180 g", (2,), False),
        ("kumin, mielony", "1 łyżeczka", (1,), False), ("kumin", "1 łyżeczka", (2,), False),
        ("czosnek, mielony", "0,5 łyżeczki", (1,), False),
        ("sos sojowy, ciemny", "1 łyżka", (1,), False), ("sos sojowy", "2 łyżki", (2,), False),
        ("bazylia", "do smaku", (1, 2), False), ("sól", "5 g", (9,), True),
    }
    # a new recipe line now lands on the merged row
    shopping_add_recipe(db, recipe(4, ("Sól", "1", "łyżeczki")), None, 2)
    assert [i["display"] for i in shopping_list(db) if i["item"] == "sól" and not i["checked"]] == ["3,84 łyżeczki"]


def test_remerge_once_runs_only_once(db):
    seed(db)
    assert remerge_once(db) == (26, 16)
    seed(db, [("sól", 1, "łyżeczka", [5]), ("sól", 1, "łyżeczka", [6])])
    assert remerge_once(db) is None  # the marker stops a second pass
    assert db.execute("SELECT count(*) FROM kitchen_cache WHERE key = 'meta:shopping-merge-v2'").fetchone()[0] == 1
    assert len(shopping_list(db)) == 18


def test_router_start_up_remerges_once(cfg):
    from nova.store import open_db as _open
    db = _open(cfg.db_path)
    seed(db)
    db.close()
    with make(cfg, FakeTecpal()) as c:
        items = c.get(f"{API}/shopping").json()["items"]
        assert len(items) == 16
        assert all({"parts", "display"} <= set(i) for i in items)
        assert next(i for i in items if i["item"] == "olej rzepakowy")["display"] == "6,67 g + 1,8 łyżki"


def test_api_lines_carry_parts_and_display(client):
    a = client.post(f"{API}/shopping", json={"item": "Cukier", "amount": 0.5, "unit": "kg"}).json()
    b = client.post(f"{API}/shopping", json={"item": "cukier", "amount": 2, "unit": "łyżki"}).json()
    assert a["id"] == b["id"] and b["parts"] == [{"amount": 500, "unit": "g"}, {"amount": 2, "unit": "łyżka"}]
    assert b["display"] == "500 g + 2 łyżki"
    (line,) = client.get(f"{API}/shopping").json()["items"]
    assert line["display"] == "500 g + 2 łyżki" and line["amount"] == 500 and line["unit"] == "g"


# --- id or name: one line per ingredient (coordinator ruling 1) ---

def test_official_onion_and_manual_cebula_are_one_line(db):
    shopping_add_recipe(db, recipe(1, ("cebula", "1", "szt", 48)), None, 2)
    line = shopping_add_item(db, "Cebula", 2, "")
    assert len(shopping_list(db)) == 1 and line["display"] == "3 szt." and line["sources"] == [1]


def test_manual_line_first_then_official_onion_gains_the_id(db):
    shopping_add_item(db, "cebula", 1, "szt")
    shopping_add_recipe(db, recipe(1, ("Cebula, posiekana", "100", "g", 48)), None, 2)
    shopping_add_recipe(db, recipe(2, ("onion", "1", "szt", 48)), None, 2)  # now found by id, name differs
    (line,) = shopping_list(db)
    assert line["display"] == "2 szt. + 100 g" and line["sources"] == [1, 2]
    assert db.execute("SELECT ingredient_id FROM kitchen_shopping").fetchone()[0] == 48


def test_cleaned_up_name_line_then_an_id_add_is_one_line_with_the_id(db):
    seed(db, [("1 cebula", 1, "", [1]), ("cebula", 2, "", [2])])
    assert remerge_existing(db) == (2, 1)
    shopping_add_recipe(db, recipe(3, ("cebula", "1", "sztuka", 48)), None, 2)
    (line,) = shopping_list(db)
    assert line["display"] == "4 szt." and line["sources"] == [1, 2, 3]
    assert db.execute("SELECT ingredient_id FROM kitchen_shopping").fetchone()[0] == 48


def test_id_lookup_wins_over_name(db):
    shopping_add_recipe(db, recipe(1, ("onion", "1", "szt", 48)), None, 2)
    shopping_add_item(db, "cebula", 1, "szt")  # no id line yet with this name: a line of its own
    shopping_add_recipe(db, recipe(2, ("cebula", "5", "szt", 48)), None, 2)
    assert [(i["item"], i["display"]) for i in shopping_list(db)] == [("onion", "6 szt."), ("cebula", "1 szt.")]


def test_remerge_joins_lines_linked_by_id_or_name_into_the_oldest(db):
    for item, amount, iid, src in (("onion", 1, 48, 1), ("cebula", 2, None, 2), ("Cebula", 3, 48, 3)):
        db.execute("INSERT INTO kitchen_shopping(item, amount, unit, sources, ingredient_id) VALUES (?,?,?,?,?)",
                   (item, amount, "szt", json.dumps([src]), iid))
    db.commit()
    assert remerge_existing(db) == (3, 1)
    (line,) = shopping_list(db)
    assert (line["item"], line["display"], line["sources"]) == ("onion", "6 szt.", [1, 2, 3])
    assert db.execute("SELECT ingredient_id FROM kitchen_shopping").fetchone()[0] == 48


def test_name_key_is_stored_and_indexed(db):
    shopping_add_item(db, "2 Ząbki czosnku (duże)", 2, "ząbki")
    assert db.execute("SELECT name_key FROM kitchen_shopping").fetchone()[0] == "czosnk"
    idx = {r[1] for r in db.execute("PRAGMA index_list(kitchen_shopping)")}
    assert {"kitchen_shopping_name", "kitchen_shopping_ingredient"} <= idx


# --- Polish plural forms, display only (coordinator ruling 2) ---

@pytest.mark.parametrize("unit, amount, want", [
    ("łyżka", 1, "łyżka"), ("łyżka", 2, "łyżki"), ("łyżka", 5, "łyżek"), ("łyżka", 0.5, "łyżki"),
    ("łyżka", 22, "łyżki"), ("łyżka", 12, "łyżek"), ("łyżka", 14, "łyżek"), ("łyżka", 21, "łyżek"),
    ("łyżka", 4, "łyżki"), ("łyżka", 1.5, "łyżki"), ("łyżka", None, "łyżka"),
    ("łyżeczka", 1, "łyżeczka"), ("łyżeczka", 2, "łyżeczki"), ("łyżeczka", 5, "łyżeczek"),
    ("łyżeczka", 0.5, "łyżeczki"), ("łyżeczka", 22, "łyżeczki"), ("łyżeczka", 12, "łyżeczek"),
    ("szczypta", 1, "szczypta"), ("szczypta", 2, "szczypty"), ("szczypta", 5, "szczypt"),
    ("szczypta", 0.5, "szczypty"), ("szczypta", 22, "szczypty"), ("szczypta", 12, "szczypt"),
    ("ząbek", 1, "ząbek"), ("ząbek", 2, "ząbki"), ("ząbek", 5, "ząbków"), ("ząbek", 0.5, "ząbki"),
    ("ząbek", 22, "ząbki"), ("ząbek", 12, "ząbków"),
    ("garść", 1, "garść"), ("garść", 2, "garście"), ("garść", 5, "garści"), ("garść", 0.5, "garście"),
    ("garść", 22, "garście"), ("garść", 12, "garści"),
    ("szt", 1, "szt."), ("szt", 2, "szt."), ("szt", 5, "szt."), ("szt", 0.5, "szt."), ("szt", 22, "szt."),
    ("szt", 12, "szt."), ("g", 5, "g"), ("szklanka", 1, "szklanka"), ("szklanka", 2, "szklanki"),
    ("szklanka", 5, "szklanek"), ("szklanka", 0.5, "szklanki"), ("op.", 1, "op."), ("op.", 3, "op."), ("op.", 5, "op."),
    ("", None, ""),
])
def test_unit_label_plural_forms(unit, amount, want):
    assert unit_label(unit, amount) == want


def test_plural_is_display_only(db):
    line = shopping_add_item(db, "masło", 5, "łyżki")
    assert line["parts"] == [{"amount": 5, "unit": "łyżka"}] and line["unit"] == "łyżka"
    assert line["display"] == "5 łyżek"


# --- review fixes ---

def test_garlic_clove_word_forms_merge_by_name(db):
    shopping_add_item(db, "ząbki czosnku", 2, "szt")
    shopping_add_item(db, "1 ząbek czosnku", 1, "szt")
    shopping_add_item(db, "ząbków czosnku", 5, "szt")
    (line,) = shopping_list(db)
    assert (line["item"], line["display"]) == ("ząbki czosnku", "8 ząbków")


def test_different_ids_same_name_merge_by_name(db):
    # ruling: no line with id 56 yet, so the name match wins and the line keeps its first id
    shopping_add_recipe(db, recipe(1, ("czosnek", "2", "ząbki", 55)), None, 2)
    shopping_add_recipe(db, recipe(2, ("Czosnek", "1", "ząbek", 56)), None, 2)
    (line,) = shopping_list(db)
    assert line["display"] == "3 ząbki" and line["sources"] == [1, 2]
    assert db.execute("SELECT ingredient_id FROM kitchen_shopping").fetchone()[0] == 55


def test_merge_into_a_line_without_parts_keeps_its_amount(db):
    db.execute("INSERT INTO kitchen_shopping(item, amount, unit, sources, name_key) "
               "VALUES ('cebula', 1, 'kg', '[1]', 'cebul')")  # a key but no parts yet
    db.commit()
    line = shopping_add_item(db, "cebula", 200, "g")
    assert line["parts"] == [{"amount": 1200, "unit": "g"}] and line["display"] == "1200 g"


def test_remerge_backfills_checked_rows_without_merging_them(db):
    seed(db, [("2 ząbki czosnku", 2, "ząbki", [1]), ("ząbki czosnku", 1, "ząbek", [2])],
         checked=("2 ząbki czosnku", "ząbki czosnku"))
    assert remerge_existing(db) == (0, 0)
    rows = db.execute("SELECT name_key, parts, checked FROM kitchen_shopping ORDER BY id").fetchall()
    assert [(r[0], json.loads(r[1]), r[2]) for r in rows] == [
        ("czosnk", [{"amount": 2, "unit": "ząbek"}], 1), ("czosnk", [{"amount": 1, "unit": "ząbek"}], 1)]
    # unchecking one makes it a normal open line that later adds find by name
    shopping_set_checked(db, db.execute("SELECT min(id) FROM kitchen_shopping").fetchone()[0], False)
    shopping_add_item(db, "czosnek", 1, "ząbek")
    line = shopping_add_item(db, "Ząbki czosnku", 3, "ząbki")
    assert line["display"] == "6 ząbków" and line["checked"] is False and len(shopping_list(db)) == 2


def test_start_up_survives_a_broken_row_and_writes_no_marker(cfg, caplog):
    import logging
    from nova.store import open_db as _open
    db = _open(cfg.db_path)
    seed(db, [("sól", 1, "łyżeczka", [1])])
    db.execute("INSERT INTO kitchen_shopping(item, amount, unit, sources) VALUES ('pieprz', 1, 'g', 'not json')")
    db.commit()
    with caplog.at_level(logging.WARNING, logger="nova.kitchenapi"), make(cfg, FakeTecpal()) as c:
        assert c.get(f"{API}/plan", params={"start": "2026-11-23"}).status_code == 200
    assert db.execute("SELECT count(*) FROM kitchen_cache WHERE key = 'meta:shopping-merge-v2'").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM kitchen_shopping").fetchone()[0] == 2  # rolled back, nothing lost
    (rec,) = [r for r in caplog.records if r.name == "nova.kitchenapi"]
    assert rec.getMessage() == "Kitchen shopping list merge skipped: JSONDecodeError"
    db.close()


# --- the owner's live leftovers (name key v2, clean-up marker v2) ---

LIVE_LEFTOVERS = [
    ("imbir", 10, "g", [1]), ("imbiru", 0.67, "", [2]), ("imbir świeży", 0.5, "łyżeczka", [3]),
    ("czosnek", None, "", [1]), ("ząbki czosnku", 3, "szt", [4]),
    ("sól", None, "", [1]), ("sól do przyprawienia", None, "", [2]),
    ("tofu", 200, "g", [1]), ("tofu, naturalne", 180, "g", [2]), ("tofu, wędzone", 180, "g", [3]),
    ("bulion warzywny, przyrządzony", 500, "ml", [1]), ("ciepły bulion warzywny", 250, "ml", [2]),
    ("dynia  zwyczajna", 300, "g", [1]), ("dynia", 200, "g", [2]),
    # different product forms: each its own line
    ("kumin", 1, "łyżeczka", [1]), ("kumin, mielony", 1, "łyżeczka", [2]), ("czosnek, mielony", 0.5, "łyżeczka", [1]),
    ("kolendra świeża", None, "", [1]), ("mielona kolendra", 1, "łyżeczka", [2]),
    ("kolendra w ziarnach", 1, "łyżeczka", [3]), ("cebula", 1, "szt", [1]), ("cebula czerwona", 1, "szt", [2]),
    ("cebula dymka", 2, "szt", [3]), ("chili mielone", 0.5, "łyżeczka", [1]), ("chili płatki", 1, "szczypta", [2]),
    ("sos sojowy", 2, "łyżka", [1]), ("sos sojowy, ciemny", 1, "łyżka", [2]),
]


def test_remerge_v2_folds_the_live_leftovers(db):
    seed(db, LIVE_LEFTOVERS)
    db.execute("INSERT INTO kitchen_cache(key, value, fetched_at) VALUES ('meta:shopping-merge-v1', '{}', 0)")
    db.commit()
    assert remerge_once(db) == (27, 20)  # the v1 marker does not stop the v2 pass
    got = {i["item"]: (i["display"], i["sources"]) for i in shopping_list(db)}
    assert got == {
        "imbir": ("10 g + 0,67 szt. + 0,5 łyżeczki", [1, 2, 3]),
        "czosnek": ("3 ząbki + do smaku", [1, 4]),
        "sól": ("do smaku", [1, 2]),
        "tofu": ("380 g", [1, 2]), "tofu, wędzone": ("180 g", [3]),
        "bulion warzywny, przyrządzony": ("750 ml", [1, 2]),
        "dynia zwyczajna": ("500 g", [1, 2]),
        "kumin": ("1 łyżeczka", [1]), "kumin, mielony": ("1 łyżeczka", [2]),
        "czosnek, mielony": ("0,5 łyżeczki", [1]),
        "kolendra świeża": ("do smaku", [1]), "mielona kolendra": ("1 łyżeczka", [2]),
        "kolendra w ziarnach": ("1 łyżeczka", [3]),
        "cebula": ("1 szt.", [1]), "cebula czerwona": ("1 szt.", [2]), "cebula dymka": ("2 szt.", [3]),
        "chili mielone": ("0,5 łyżeczki", [1]), "chili płatki": ("1 szczypta", [2]),
        "sos sojowy": ("2 łyżki", [1]), "sos sojowy, ciemny": ("1 łyżka", [2]),
    }
    ginger = next(i for i in shopping_list(db) if i["item"] == "imbir")
    assert ginger["parts"] == [{"amount": 10, "unit": "g"}, {"amount": 0.67, "unit": "szt"},
                               {"amount": 0.5, "unit": "łyżeczka"}]
    assert remerge_once(db) is None
    # later adds land on the merged lines
    assert shopping_add_item(db, "2 cm imbiru", 1, "")["display"] == "10 g + 1,67 szt. + 0,5 łyżeczki"
    assert shopping_add_item(db, "Ząbek czosnku", 1, "")["display"] == "4 ząbki + do smaku"


# --- a leading unit word in the name works like a count noun ---

@pytest.mark.parametrize("a, b", [
    ("1 łyżka oliwy", "oliwa"), ("2 łyżki masła", "masło"), ("łyżek oleju", "olej"),
    ("łyżeczka cynamonu", "cynamon"), ("2 łyżeczki papryki", "papryka"), ("łyżeczek kuminu", "kumin"),
    ("szklanka mleka", "mleko"), ("2 szklanki bulionu", "bulion"), ("szklanek śmietany", "śmietana"),
    ("opakowanie tofu", "tofu"), ("2 opakowania drożdży", "drożdże"),
])
def test_leading_unit_word_leaves_the_key(a, b):
    assert normalise_name(a) == normalise_name(b)


@pytest.mark.parametrize("name, unit, amount, want", [
    ("1 łyżka oliwy", "", 1, [{"amount": 1, "unit": "łyżka"}]),
    ("łyżeczki soli", "szt", 2, [{"amount": 2, "unit": "łyżeczka"}]),
    ("szklanki mleka", "", 2, [{"amount": 2, "unit": "szklanka"}]),
    ("opakowanie tofu", "", 1, [{"amount": 1, "unit": "op."}]),
    ("szklanka mleka", "ml", 250, [{"amount": 250, "unit": "ml"}]),  # a real unit stays
])
def test_leading_unit_word_becomes_the_unit(db, name, unit, amount, want):
    assert shopping_add_item(db, name, amount, unit)["parts"] == want


def test_spoon_of_oil_merges_with_oil(db):
    shopping_add_item(db, "oliwa", 2, "łyżki")
    line = shopping_add_item(db, "1 łyżka oliwy", 1, "")
    assert (line["item"], line["display"], len(shopping_list(db))) == ("oliwa", "3 łyżki", 1)


@pytest.mark.parametrize("a, b", [("puszka pomidorów", "pomidory"), ("kostka masła", "masło"),
                                  ("kostka rosołowa", "rosół"), ("2 puszki ciecierzycy", "ciecierzyca")])
def test_tins_and_cubes_are_product_forms(a, b):
    assert normalise_name(a) != normalise_name(b)


def test_tin_of_tomatoes_stays_its_own_line(db):
    shopping_add_item(db, "pomidory", 500, "g")
    line = shopping_add_item(db, "puszka pomidorów", 1, "")
    assert line["parts"] == [{"amount": 1, "unit": "szt"}] and len(shopping_list(db)) == 2


# --- review round: idempotent clean-up, exact fillers, fleeting e before k/c/w ---

def test_remerge_is_idempotent_and_keeps_a_stored_piece_count(db):
    from nova.kitchenplan import _remerge
    db.execute("INSERT INTO kitchen_shopping(item, amount, unit, sources, name_key, parts) VALUES "
               "('ząbki czosnku', 1, 'szt', '[1]', 'czosnk', '[{\"amount\": 1, \"unit\": \"szt\"}]')")
    db.commit()
    snap = lambda: db.execute("SELECT item, amount, unit, sources, name_key, parts FROM kitchen_shopping").fetchall()
    _remerge(db)
    first = snap()
    _remerge(db)
    assert snap() == first
    assert json.loads(first[0][5]) == [{"amount": 1, "unit": "szt"}]  # a stored szt part is not turned into a clove


def test_old_row_without_parts_still_gets_the_count_unit(db):
    seed(db, [("ząbki czosnku", 3, "szt", [1])])
    remerge_existing(db)
    assert shopping_list(db)[0]["parts"] == [{"amount": 3, "unit": "ząbek"}]


def test_a_pass_leaves_checked_parts_alone(db):
    db.execute("INSERT INTO kitchen_shopping(item, amount, unit, sources, parts, checked) VALUES "
               "('ząbki czosnku', 1, 'szt', '[1]', '[{\"amount\": null, \"unit\": \"szczypta\"}, "
               "{\"amount\": 1, \"unit\": \"szt\"}]', 1)")
    db.commit()
    before = db.execute("SELECT amount, unit, parts FROM kitchen_shopping").fetchone()
    remerge_existing(db)
    remerge_existing(db)
    assert db.execute("SELECT amount, unit, parts FROM kitchen_shopping").fetchone() == before
    assert db.execute("SELECT name_key FROM kitchen_shopping").fetchone()[0] == "czosnk"


@pytest.mark.parametrize("a, b", [("seler", "selera"), ("majonez", "majonezu"), ("kotlet", "kotleta"),
                                  ("czosnek", "czosnku"), ("marchew", "marchwi"), ("kminek", "kminku"),
                                  ("boczek", "boczku")])
def test_fleeting_e_only_before_k_c_w(a, b):
    assert stem_word(a) == stem_word(b)


def test_fillers_are_exact_words():
    assert normalise_name("musztarda gruboziarnista") != normalise_name("musztarda")
    assert normalise_name("małże") == "małż"  # not eaten by the "mały" forms


@pytest.mark.parametrize("a, b", [
    ("drobna sól", "sól"), ("cukier drobny", "cukier"), ("drobne kasza", "kasza"), ("świeżego imbiru", "imbir"),
    ("małe cebule", "cebula"), ("duże jajka", "jajko"), ("średnia marchew", "marchew"), ("średnich ziemniaków", "ziemniaki"),
    ("dojrzałe pomidory", "pomidory"), ("cebula, grubo posiekana", "cebula"), ("ciepłej wody", "ciepła wody"),
])
def test_filler_forms_are_dropped(a, b):
    assert normalise_name(a) == normalise_name(b)


def test_live_v1_clove_row_keeps_its_stored_szt_part(db):
    # rows the v1 pass already wrote carry parts, so their szt stays szt (it may be a whole bulb)
    for item, parts, src in (("czosnek", [{"amount": None, "unit": ""}], 1),
                             ("ząbki czosnku", [{"amount": 3, "unit": "szt"}], 4)):
        db.execute("INSERT INTO kitchen_shopping(item, amount, unit, sources, name_key, parts) VALUES (?,?,?,?,?,?)",
                   (item, parts[0]["amount"], parts[0]["unit"], json.dumps([src]), item, json.dumps(parts)))
    db.commit()
    assert remerge_existing(db) == (2, 1)
    (line,) = shopping_list(db)
    assert (line["item"], line["display"]) == ("czosnek", "3 szt. + do smaku")
