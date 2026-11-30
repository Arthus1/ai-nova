"""A fake Tecpal / Monsieur Cuisine upstream for the Kitchen tests (no real server is ever called)."""
import base64
import copy
import json
import re
from pathlib import Path

import httpx

from nova.net import Outbound

FIXTURES = Path(__file__).parent / "fixtures" / "kitchen"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==")


OFFICIAL_NAMES = {48486: "makaron penne (rurki)", 2811059: "makaron", 1107993: "makaron świderki"}

GUIDE = {"guide": {
    "level_options": [{"id": 1, "name": "łatwe", "term_order": "1"}, {"id": 2, "name": "trudne", "term_order": "3"}],
    "category_options": [{"id": 230, "name": "Zupy", "slug": "zupy"}],
    "serving_units": [{"unit_name": "porcje"}],
    "ingredient_units": [{"unit_name": "gram", "unit_short_name": "g"}, {"unit_name": "sztuka"}],
    "device_options": [{"id": 13, "name": "Monsieur Cuisine Smart", "slug": "mc-smart"}]}}


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


class FakeTecpal:
    """An httpx.MockTransport handler. `override[(method, path)]` injects a response for a test."""

    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.override: dict[tuple[str, str], httpx.Response] = {}
        self.proxy_calls: list[tuple[dict, httpx.Request]] = []
        self.ajax_calls: list[httpx.Request] = []
        self.media_status = ["3"]  # what GET api/v1/media says on each poll (the last one repeats)
        self.fail_create: int | None = None  # make POST api/v3/auth/user/recipes/ answer this status
        self.uploads: list[httpx.Request] = []
        self.own = {4242: copy.deepcopy(fixture("proxy-my-recipe-4242.json")["data"]["recipe"])}  # my recipes by id

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        if (request.method, path) in self.override:
            return self.override[(request.method, path)]
        host = request.url.host
        if host == "www.monsieur-cuisine.com" and request.method == "POST" and path == "/proxy-api":
            return self._proxy(request)
        if host == "www.monsieur-cuisine.com" and request.method == "POST" and path == "/wp-admin/admin-ajax.php":
            self.ajax_calls.append(request)
            return httpx.Response(200, json=GUIDE)
        if host == "storage.googleapis.com" and request.method == "PUT":
            self.uploads.append(request)
            return httpx.Response(200)
        if host == "mc-web-user-content-cdn.tecpal.com":
            return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
        if host == "mc-api.tecpal.com" and request.method == "GET":
            if path == "/api/v1/recipes/filters":
                return httpx.Response(200, json=fixture("filters.json"))
            if re.fullmatch(r"/api/v1/recipes/search/page/\d+", path):
                return httpx.Response(200, json=fixture("search-page-1.json"))
            if m := re.fullmatch(r"/api/v2/recipes/(\d+)", path):
                if m.group(1) == "1905799":
                    return httpx.Response(200, json=fixture("recipe-1905799.json"))
                if m.group(1) == "277714":
                    return httpx.Response(200, json=self._official(request))
                return httpx.Response(404, json={"code": 40401, "message": "Recipe not found"})
            if re.fullmatch(r"/api/v1/recipe-reviews/recipes/\d+/reviews", path):
                return httpx.Response(200, json=fixture("reviews-1905799.json"))
        return httpx.Response(404, json={"code": 40400, "message": f"no fake route for {request.method} {path}"})


    def _official(self, request: httpx.Request) -> dict:
        """Like upstream: official recipes carry ingredient names only when the request looks like the website."""
        body = fixture("recipe-277714-nameless.json")
        if request.headers.get("device-type") == "web":
            for sv in body["data"]["recipe"]["servingSizes"]:
                for ing in sv["ingredients"]:
                    ing["name"] = OFFICIAL_NAMES[ing["systemIngredientId"]]
        return body

    def _proxy(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.proxy_calls.append((body, request))
        endpoint, method = body.get("endpoint", ""), body.get("method")
        if method == "GET" and endpoint == "api/v1/users":
            return httpx.Response(200, json=fixture("proxy-users.json"))
        if method == "GET" and re.fullmatch(r"api/v2/bookmarks/recipe/details/page/\d+/size/\d+.*", endpoint):
            return httpx.Response(200, json=fixture("proxy-bookmarks-page-1.json"))
        if endpoint == "api/v2/bookmarks/recipe" and method in ("POST", "PUT"):
            return httpx.Response(200, json={"code": 0, "message": "ok", "data": {}})
        if method == "GET" and endpoint.startswith("api/v1/ingredients/quick-search?"):
            return httpx.Response(200, json={"code": 0, "data": {"ingredients": [
                {"systemIngredientId": 31, "name": "marchew", "unit": "g"}, {"systemIngredientId": 32, "name": "marchewka baby"}]}})
        if method == "POST" and endpoint == "api/v1/media/image/upload-url":
            return httpx.Response(200, json={"code": 0, "data": {
                "url": "https://storage.googleapis.com/mc-recipe-web-fake/up?sig=1",
                "extraHeaders": {"x-goog-meta-a": "b"}, "mediaId": 900}})
        if method == "GET" and endpoint.startswith("api/v1/media?"):
            status = self.media_status.pop(0) if len(self.media_status) > 1 else self.media_status[0]
            return httpx.Response(200, json={"code": 0, "data": {"media": [{"id": 900, "uploadStatus": status}]}})
        if method == "POST" and endpoint == "api/v3/auth/user/recipes/":
            if self.fail_create:
                return httpx.Response(self.fail_create, text="upstream broke")
            self.own[5000] = {"id": 5000, "title": body["payload"]["title"], "status": "draft", "servingSizes": []}
            return httpx.Response(200, json={"code": 0, "data": {"recipe": {"id": 5000}}})
        if endpoint.startswith("api/v3/auth/user/recipes"):
            return self._own(body, endpoint, method)
        return httpx.Response(404, json={"code": 40400, "message": f"no fake proxy route for {method} {endpoint}"})

    def _own(self, body: dict, endpoint: str, method: str) -> httpx.Response:
        ok = {"code": 0, "message": "ok", "data": {}}
        if method == "GET" and endpoint.startswith("api/v3/auth/user/recipes?"):
            return httpx.Response(200, json=fixture("proxy-my-recipes.json"))
        m = re.fullmatch(r"api/v3/auth/user/recipes/(\d+)", endpoint)
        if not m:
            return httpx.Response(404, json={"code": 40400, "message": f"no fake proxy route for {method} {endpoint}"})
        rid = int(m.group(1))
        if method == "GET":  # a foreign id is a 200 with an empty body, like upstream
            return httpx.Response(200, json={"code": 0, "message": "ok", "data": {"recipe": self.own.get(rid)}})
        if method == "PATCH":
            self.own[rid]["status"] = body["payload"]["status"]
        elif method == "PUT":
            self.own[rid]["title"] = body["payload"]["title"]
        return httpx.Response(200, json=ok)


def fake_outbound(fake: FakeTecpal) -> Outbound:
    return Outbound(httpx.MockTransport(fake))
