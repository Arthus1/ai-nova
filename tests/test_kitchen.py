import httpx
import pytest

from nova.config import Config
from nova.kitchen import Kitchen
from nova.kitchenhttp import KitchenError, Pacer
from nova.net import Outbound
from nova.store import open_db

from kitchen_fakes import FakeTecpal, fake_outbound, fixture


def make(tmp_path):
    fake = FakeTecpal()
    out = fake_outbound(fake)
    cfg = Config(data_dir=tmp_path)
    k = Kitchen(cfg, out, open_db(tmp_path / "n.db"), Pacer(0, 0))
    return k, fake, out


def test_search_params_match_pgreda(tmp_path):
    k, _, _ = make(tmp_path)
    p = k.search_params(q="zupa", category=["586"], complexity="łatwe", duration_max=30, rating_min=4)
    for pair in [("q", "zupa"), ("filters[deviceType]", "MC3.0"), ("filters[category][]", "586"),
                 ("filters[complexity]", "łatwe"), ("filters[duration][to]", "30"),
                 ("filters[rating][from]", "4"), ("sortBy[0][field]", "popularity"),
                 ("sortBy[0][direction]", "DESC")]:
        assert pair in p


async def test_search_normalises_fixture(tmp_path):
    k, _, _ = make(tmp_path)
    page = await k.search()
    raw = fixture("search-page-1.json")["data"]["recipes"][0]
    assert page.total == 8 and page.page == 1 and page.total_pages == 1
    c = page.recipes[0]
    assert c.id == raw["id"] and c.duration_min == 75 and c.prep_min == 30 and c.rating == 4.8
    assert c.categories == ["Zupy & danie jednogarnkowe"]
    assert c.image.startswith("/api/kitchen/v1/img?u=https%3A%2F%2F")
    assert f"/#kitchen/recipe/{c.id}" in c.markdown and "★ 4.8" in c.markdown


async def test_search_is_cached(tmp_path):
    k, fake, _ = make(tmp_path)
    await k.search(q="leczo")
    await k.search(q="leczo")
    assert len(fake.calls) == 1
    assert fake.calls[0].headers["accept-language"] == "pl-PL"


async def test_recipe_detail_normalises_fixture(tmp_path):
    k, _, _ = make(tmp_path)
    r = await k.recipe(1905799)
    assert r.name == "Zupa leczo" and len(r.servings) == 1 and r.servings[0].amount == 4
    ing = r.servings[0].ingredient_groups[0].ingredients[0]
    assert ing.name == "olej" and ing.ingredient_id is None
    step = r.servings[0].steps[0]
    assert step.device.mode == "scale" and step.device.weight == 10
    assert len(r.nutrients) == 4 and r.default_serving_id == 1 and r.tips == ""


async def test_reviews_send_request_id(tmp_path):
    k, fake, _ = make(tmp_path)
    page = await k.reviews(1905799)
    assert fake.calls[0].headers["x-request-id"]
    assert len(page.reviews) == 2 and page.total == 43 and page.total_pages == 9
    assert [r.author for r in page.reviews] == ["Recenzent 1", "Recenzent 2"]


async def test_card_without_image(tmp_path):
    k, fake, _ = make(tmp_path)
    body = fixture("search-page-1.json")
    body["data"]["recipes"][0]["thumbnail"] = None
    fake.override[("GET", "/api/v1/recipes/search/page/1")] = httpx.Response(200, json=body)
    c = (await k.search()).recipes[0]
    assert c.image is None and "![" not in c.markdown


async def test_tips_html_becomes_text(tmp_path):
    k, fake, _ = make(tmp_path)
    body = fixture("recipe-1905799.json")
    body["data"]["recipe"]["hintsAndTips"] = "<p>Uwaga&nbsp;gorące</p>\n<ul><li>jeden</li>  <li>dwa</li></ul>"
    fake.override[("GET", "/api/v2/recipes/1905799")] = httpx.Response(200, json=body)
    assert (await k.recipe(1905799)).tips == "Uwaga gorące jeden dwa"


async def test_unknown_recipe_is_404(tmp_path):
    k, _, _ = make(tmp_path)
    with pytest.raises(KitchenError) as e:
        await k.recipe(42)
    assert e.value.status == 404


async def test_all_calls_note_kitchen_public(tmp_path):
    k, _, out = make(tmp_path)
    await k.filters()
    await k.search()
    await k.recipe(1905799)
    await k.reviews(1905799)
    assert {c["reason"] for c in out.connections()} == {"kitchen.public"} and len(out.connections()) == 4


async def test_grouped_ingredients_ordered(tmp_path):
    k, fake, _ = make(tmp_path)
    body = fixture("recipe-1905799.json")
    sv = body["data"]["recipe"]["servingSizes"][0]
    sv["ingredientGroups"] = [{"order": 1, "id": 78, "name": "Sos"}, {"order": 0, "id": 77, "name": "Ciasto"}]
    sv["ingredients"] = [
        {"order": 3, "name": "mąka", "amount": "1", "unit": "g", "systemIngredientId": 5, "ingredientGroupId": 77},
        {"order": 0, "name": "sól", "amount": "1", "unit": "g", "systemIngredientId": -1, "ingredientGroupId": 78},
        {"order": 1, "name": "woda", "amount": "1", "unit": "g", "systemIngredientId": -1, "ingredientGroupId": None},
        {"order": 2, "name": "cukier", "amount": "1", "unit": "g", "systemIngredientId": -1, "ingredientGroupId": 999},
        {"order": 1, "name": "jajko", "amount": "1", "unit": "", "systemIngredientId": -1, "ingredientGroupId": 77},
    ]
    fake.override[("GET", "/api/v2/recipes/1905799")] = httpx.Response(200, json=body)
    groups = (await k.recipe(1905799)).servings[0].ingredient_groups
    assert [(g.name, [i.name for i in g.ingredients]) for g in groups] == [
        (None, ["woda", "cukier"]), ("Ciasto", ["jajko", "mąka"]), ("Sos", ["sól"])]
    assert groups[1].ingredients[1].ingredient_id == 5


async def test_unpublished_recipe_is_409(tmp_path):
    k, fake, _ = make(tmp_path)
    fake.override[("GET", "/api/v2/recipes/7")] = httpx.Response(409, json={"code": 40900, "message": "not published"})
    with pytest.raises(KitchenError) as e:
        await k.recipe(7)
    assert e.value.status == 409 and e.value.message == "This recipe is not published."


async def test_minor_normalisation(tmp_path):
    k, fake, _ = make(tmp_path)
    body = fixture("recipe-1905799.json")
    r = body["data"]["recipe"]
    r["hintsAndTips"] = "<style>p{}</style>Sól<b>ka</b> &amp;lt; <script>x()</script><br>pieprz"
    r["nutrients"] = [{"name": "Fat", "unit": "g", "amount": 3, "amountFloat": None}]
    r["name"] = "Zupa [x]"
    fake.override[("GET", "/api/v2/recipes/1905799")] = httpx.Response(200, json=body)
    d = await k.recipe(1905799)
    assert d.tips == "Sólka &lt; pieprz" and d.nutrients[0].amount == 3
    assert "[Zupa \\[x\\]]" in d.markdown


async def test_public_calls_send_the_websites_headers(tmp_path):
    k, fake, _ = make(tmp_path)
    await k.recipe(277714)
    await k.recipe(1905799)
    ids = set()
    for call in fake.calls:
        h = call.headers
        assert h["device-type"] == "web" and h["accept-language"] == "pl-PL"
        assert h["origin"] == "https://www.monsieur-cuisine.com"
        assert h["referer"] == "https://www.monsieur-cuisine.com/pl/"
        assert h["user-agent"].startswith("Mozilla/5.0")
        ids.add(h["x-request-id"])
    assert len(ids) == len(fake.calls) == 2  # a fresh id per call


async def test_official_recipe_carries_names_only_with_the_web_headers(tmp_path):
    k, fake, _ = make(tmp_path)
    ings = (await k.recipe(277714)).servings[0].ingredient_groups[0].ingredients
    assert ings[0].name == "makaron penne (rurki)" and ings[0].ingredient_id == 48486
    assert fake._official(httpx.Request("GET", "https://mc-api.tecpal.com/api/v2/recipes/277714")
                          )["data"]["recipe"]["servingSizes"][0]["ingredients"][0]["name"] is None


async def test_old_format_cache_rows_are_not_used(tmp_path):
    k, fake, _ = make(tmp_path)
    stale = (await k.recipe(1905799)).model_dump()
    stale["name"] = "STALE"
    k.cache.put("recipe:pl-PL:1905799", stale)
    k.cache.put("search:pl-PL:x:1", {"total": 0, "page": 1, "total_pages": 0, "recipes": []})
    assert (await k.recipe(1905799)).name == "Zupa leczo"
    assert (await k.search()).total == 8


def test_ingredient_name_fallbacks():
    from nova.kitchen import _ingredient
    cat = {"name": "Makarony"}
    assert _ingredient({"name": None, "description": "makaron", "systemIngredientId": 5}).name == "makaron"
    assert _ingredient({"name": "", "description": None, "systemIngredientId": 5, "ingredientCategory": cat}
                       ).name == "Makarony (#5)"
    assert _ingredient({"name": " ", "ingredientCategory": cat}).name == "Makarony"
    assert _ingredient({"name": None}).name == ""
    assert _ingredient({"name": "olej", "description": "x"}).name == "olej"


async def test_nameless_recipe_still_shows_readable_names(tmp_path):
    k, fake, _ = make(tmp_path)
    body = fixture("recipe-277714-nameless.json")
    fake.override[("GET", "/api/v2/recipes/277714")] = httpx.Response(200, json=body)
    names = [i.name for i in (await k.recipe(277714)).servings[0].ingredient_groups[0].ingredients]
    assert names == ["Makarony (#48486)", "Makarony (#2811059)", "Makarony (#1107993)"]


async def test_public_get_timeout_is_502_did_not_answer(tmp_path):
    def boom(request):
        raise httpx.ConnectTimeout("slow")
    k = Kitchen(Config(data_dir=tmp_path), Outbound(httpx.MockTransport(boom)), open_db(tmp_path / "n.db"), Pacer(0, 0))
    with pytest.raises(KitchenError) as e:
        await k.recipe(1905799)
    assert e.value.status == 502 and e.value.message.startswith("Monsieur Cuisine did not answer (")


def test_put_payload_null_amount_is_empty():
    from nova.kitchen import _serving_to_put_payload
    out = _serving_to_put_payload({"ingredientGroups": [{"ingredients": [
        {"name": "sól", "amount": None}, {"name": "woda", "amount": 2}, {"name": "pieprz"}]}]})
    assert [i["amount"] for i in out["ingredientGroups"][0]["ingredients"]] == ["", "2", ""]


async def test_card_carries_source(tmp_path):
    k, _, _ = make(tmp_path)
    page = await k.search()
    assert [c.source for c in page.recipes] == ["member", "member", "member"]


async def test_search_source_filter_reaches_tecpal(tmp_path):
    k, fake, _ = make(tmp_path)
    await k.search(source="official")
    assert fake.calls[-1].url.params.get_list("filters[source]") == ["official"]
    await k.search()
    assert fake.calls[-1].url.params.get_list("filters[source]") == []


async def test_search_unknown_source_is_400(tmp_path):
    k, fake, _ = make(tmp_path)
    with pytest.raises(KitchenError) as err:
        await k.search(source="community")
    assert err.value.status == 400 and "official" in str(err.value)
    assert fake.calls == []
