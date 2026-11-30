"""bin/nova-mcp.py: the agents' Home and skill tools, as a stdio MCP server calling NOVA's REST routes."""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "nova-mcp.py"
TOOLS = ["home_list_devices", "home_get_state", "home_control",
         "skill_create", "skill_patch", "skill_edit", "skill_write_file", "skill_delete"]
KITCHEN_TOOLS = ["kitchen_filters", "kitchen_search", "kitchen_recipe", "kitchen_favorites", "kitchen_favorite_add",
                 "kitchen_plan_add", "kitchen_shopping_add", "kitchen_cards"]
MEDIA_TOOLS = ["media_play", "media_control"]
IMG7 = "[![Tomato soup](/api/kitchen/v1/img?u=https%3A%2F%2Fcdn.test%2F7.jpg)](/#kitchen/recipe/7)"
MD7 = IMG7 + "\n**[Tomato soup](/#kitchen/recipe/7)** · 30 min · easy · ★ 4.5"
MD9 = "[![Leczo](/api/kitchen/v1/img?u=https%3A%2F%2Fcdn.test%2F9.jpg)](/#kitchen/recipe/9)\n**[Leczo](/#kitchen/recipe/9)**"
RECIPE = {
    "id": 7, "translation_id": 70, "name": "Tomato soup", "duration_min": 30, "complexity": "easy", "rating": 4.5, "markdown": MD7,
    "description": "Warm.", "default_serving_id": 2,
    "servings": [
        {"id": 1, "amount": 2, "unit": "portions", "ingredient_groups": [], "steps": []},
        {"id": 2, "amount": 4, "unit": "portions",
         "ingredient_groups": [{"name": "Soup", "ingredients": [{"name": "Tomato", "amount": 500, "unit": "g"},
                                                                  {"name": "Salt", "amount": None, "unit": None}]}],
         "steps": [{"order": 2, "title": "", "text": "Blend.", "device": {}},
                   {"order": 1, "title": "Cook", "text": "Cook the tomatoes.",
                    "device": {"mode": "Cook", "temperature": 100, "speed": "1", "time_s": 600, "weight": 10}}]}],
    "nutrients": [{"name": "Energy", "unit": "kcal", "amount": 120}],
}


@pytest.fixture
def fake_nova():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            seen.append(("GET", self.path, None, self.headers.get("x-nova-token")))
            if self.path == "/api/kitchen/v1/filters":
                self._send(200, [{"identifier": "category", "name": "Category", "type": "multi", "extra": 1,
                                  "options": [{"identifier": "vegetarian", "name": "Vegetarian", "x": 1}]}])
            elif self.path.startswith("/api/kitchen/v1/search"):
                if "q=boom" in self.path:
                    self._send(403, {"error": "Kitchen is not connected."})
                else:
                    self._send(200, {"total": 12, "page": 1, "total_pages": 2, "recipes": [
                        {"id": 7, "translation_id": 70, "name": "Tomato soup", "duration_min": 30,
                         "complexity": "easy", "rating": 4.5, "source": "official",
                         "image": "/api/kitchen/v1/img?u=https%3A%2F%2Fcdn.test%2F7.jpg",
                         "url": "https://www.monsieur-cuisine.com/pl/recipe/7",
                         "categories": ["Soups", "Starters", "Quick", "Vegan"], "markdown": MD7},
                        {"id": 8, "translation_id": None, "name": "Bread", "markdown": "**Bread**"}]})
            elif self.path.startswith("/api/kitchen/v1/favorites"):
                self._send(200, {"total": 1, "page": 1, "total_pages": 1, "recipes": [
                    {"id": 7, "translation_id": 70, "name": "Tomato soup", "source": "member", "rating": 4.0,
                     "url": "https://www.monsieur-cuisine.com/pl/recipe/7", "markdown": MD7}]})
            elif self.path == "/api/kitchen/v1/recipes/7":
                self._send(200, RECIPE)
            elif self.path == "/api/kitchen/v1/recipes/9":
                self._send(200, {"id": 9, "name": "Leczo", "markdown": MD9})
            elif self.path == "/api/player":
                self._send(200, {"state": "paused", "title": "Metallica: One", "volume": 40, "video": False,
                                 "position": 3.0})
            elif self.path.startswith("/api/home/entities"):
                self._send(200, {"entities": [{"entity_id": "light.desk", "state": "on"}]})
            else:
                self._send(404, {"error": "no"})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            seen.append(("POST", self.path, body, self.headers.get("x-nova-token")))
            if self.path == "/api/memory/mcp":
                args = body["params"]["arguments"]
                self._send(200, {"jsonrpc": "2.0", "id": body["id"], "result": {
                    "content": [{"type": "text", "text": f"Stored with id: m-1 ({args['content']})"}]}})
            elif self.path == "/api/skills/manage":
                if body.get("name") == "broken":
                    self._send(400, {"success": False, "error": "Security scan blocked it"})
                else:
                    self._send(200, {"success": True, "message": f"Skill {body['action']} ok"})
            elif self.path == "/api/kitchen/v1/favorites":
                self._send(200, {"translation_id": body["translation_id"], "favorite": True})
            elif self.path == "/api/kitchen/v1/plan":
                if body.get("slot") == "brunch":
                    self._send(400, {"error": "slot must be breakfast, lunch, dinner or snack."})
                else:
                    self._send(201, {"id": 1, "day": body["day"], "slot": body["slot"], "name": "Tomato soup",
                                     "servings": body["servings"]})
            elif self.path == "/api/kitchen/v1/shopping/from-recipe":
                self._send(200, {"items": [{"id": 1}, {"id": 2}]})
            elif self.path == "/api/player":
                if body.get("words") == "off":
                    self._send(409, {"error": "The player is switched off ([player] enabled in nova.toml)."})
                elif body["action"] == "play":
                    self._send(200, {"state": "playing", "title": "Metallica: One", "volume": 40, "video": False,
                                     "position": 0.1, "answer": "Playing: Metallica: One."})
                else:
                    self._send(200, {"state": "idle", "title": None, "volume": 40, "video": False, "position": None,
                                     "answer": "Stopped." if body["action"] == "stop" else "Volume 30."})
            elif self.path == "/api/home/action":
                self._send(200, {"ok": True, "state": "off"})
            else:
                self._send(404, {"error": "no"})

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", seen
    server.shutdown()


def talk(url, messages, env_extra=None):
    env = {"NOVA_URL": url, "NOVA_TOKEN": "test-token", "PATH": "/usr/bin:/bin", **(env_extra or {})}
    lines = "".join(json.dumps(m) + "\n" for m in messages)
    out = subprocess.run([sys.executable, str(SCRIPT)], input=lines, capture_output=True, text=True,
                         env=env, timeout=20).stdout
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def call(i, name, args):
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}


def text(answer):
    return answer["result"]["content"][0]["text"]

MEMORY_TOOL_NAMES = ["memory_store", "memory_search", "memory_get_user_model", "memory_batch", "memory_delete"]


def test_initialize_and_the_tools(fake_nova):
    url, seen = fake_nova
    init, listed = talk(url, [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                              {"jsonrpc": "2.0", "method": "notifications/initialized"},
                              {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}])
    assert init["result"]["serverInfo"]["name"] == "nova"
    tools = {t["name"]: t for t in listed["result"]["tools"]}
    assert sorted(tools) == sorted(TOOLS + KITCHEN_TOOLS + MEDIA_TOOLS + MEMORY_TOOL_NAMES)
    play, control = (tools[name]["inputSchema"] for name in MEDIA_TOOLS)
    assert play["required"] == ["query"] and set(play["properties"]) == {"query", "video"}
    assert play["properties"]["video"]["type"] == "boolean"
    assert control["required"] == ["action"] and control["properties"]["action"]["enum"] == [
        "pause", "resume", "stop", "next", "previous", "volume", "status"]
    assert (control["properties"]["value"]["minimum"], control["properties"]["value"]["maximum"]) == (0, 100)
    assert "never start mpv or yt-dlp from the shell" in tools["media_play"]["description"]
    assert tools["home_control"]["inputSchema"]["required"] == ["entity_id", "service"]
    assert tools["skill_patch"]["inputSchema"]["required"] == ["name", "old_string", "new_string"]
    assert seen == []  # answered without NOVA


def test_home_tools_call_nova(fake_nova):
    url, seen = fake_nova
    listed, state, done = talk(url, [
        call(1, "home_list_devices", {"area": "Office", "domain": "light"}),
        call(2, "home_get_state", {"entity_id": "light.desk"}),
        call(3, "home_control", {"entity_id": "light.desk", "service": "turn_off"}),
    ], {"NOVA_RUN_ID": "nova-r-1"})
    assert '"light.desk"' in text(listed) and '"state": "on"' in text(state)
    assert text(done) == 'Done: light.desk turn_off → state now "off"'
    assert seen[0][1] == "/api/home/entities?compact=1&area=Office&domain=light" and seen[0][3] == "test-token"
    assert seen[2][2] == {"entity_id": "light.desk", "service": "turn_off", "data": None, "confirm": False,
                          "actor": "agent", "run_id": "nova-r-1"}


def test_media_tools_call_the_player_api(fake_nova):
    url, seen = fake_nova
    played, watched, stopped, volume, status, off = talk(url, [
        call(1, "media_play", {"query": "one by metallica"}),
        call(2, "media_play", {"query": "one by metallica", "video": True}),
        call(3, "media_control", {"action": "stop"}),
        call(4, "media_control", {"action": "volume", "value": 30}),
        call(5, "media_control", {"action": "status"}),
        call(6, "media_play", {"query": "off"}),
    ])
    assert text(played) == "Playing: Metallica: One." and "isError" not in played["result"]
    assert text(stopped) == "Stopped." and text(volume) == "Volume 30."
    assert text(status) == "Paused: Metallica: One. Volume 40."
    assert off["result"]["isError"] is True
    assert text(off) == "Not done: The player is switched off ([player] enabled in nova.toml)."
    assert [(m, p, b) for m, p, b, _ in seen] == [
        ("POST", "/api/player", {"action": "play", "words": "one by metallica", "video": False}),
        ("POST", "/api/player", {"action": "play", "words": "one by metallica", "video": True}),
        ("POST", "/api/player", {"action": "stop"}),
        ("POST", "/api/player", {"action": "volume", "value": 30}),
        ("GET", "/api/player", None),
        ("POST", "/api/player", {"action": "play", "words": "off", "video": False}),
    ] and all(token == "test-token" for *_, token in seen)


def test_skill_tools_call_the_manage_api(fake_nova):
    url, seen = fake_nova
    made, refused = talk(url, [
        call(1, "skill_patch", {"name": "brain", "old_string": "a", "new_string": "b"}),
        call(2, "skill_create", {"name": "broken", "content": "---\nname: broken\n---\n"}),
    ])
    assert text(made) == "Skill patch ok" and "isError" not in made["result"]
    assert refused["result"]["isError"] is True and text(refused) == "Security scan blocked it"
    assert seen[0][2] == {"action": "patch", "name": "brain", "old_string": "a", "new_string": "b"}


def test_nova_down_is_a_tool_error_not_a_crash():
    answer, = talk("http://127.0.0.1:9", [call(1, "home_get_state", {"entity_id": "light.desk"})])
    assert answer["result"]["isError"] is True and "NOVA did not answer" in text(answer)


def test_the_preflight_probe_calls_nova_mcp(fake_nova, monkeypatch):
    from nova.preflight import mcp_call
    url, seen = fake_nova
    monkeypatch.setenv("NOVA_URL", url)
    monkeypatch.setenv("NOVA_TOKEN", "test-token")
    assert '"state": "on"' in mcp_call("home_get_state", {"entity_id": "light.desk"})
    assert seen[0][1].startswith("/api/home/entities")


def test_kitchen_tools_listed(fake_nova):
    url, _ = fake_nova
    _, listed = talk(url, [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                           {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}])
    tools = {t["name"]: t for t in listed["result"]["tools"]}
    assert set(KITCHEN_TOOLS) <= set(tools) and set(TOOLS) <= set(tools)
    assert tools["kitchen_recipe"]["inputSchema"]["required"] == ["id"]
    assert "markdown" in tools["kitchen_search"]["description"]
    for name in ("kitchen_search", "kitchen_recipe", "kitchen_favorites"):
        assert "tid" in tools[name]["description"]
    assert "`tid`" in tools["kitchen_favorite_add"]["description"]


def test_kitchen_filters_are_reduced(fake_nova):
    url, seen = fake_nova
    answer, = talk(url, [call(1, "kitchen_filters", {})])
    assert json.loads(text(answer)) == [{"identifier": "category", "name": "Category", "type": "multi",
                                          "options": [{"id": "vegetarian", "name": "Vegetarian"}]}]
    assert seen[0][1] == "/api/kitchen/v1/filters"
    only, none = talk(url, [call(1, "kitchen_filters", {"group": "category"}),
                            call(2, "kitchen_filters", {"group": "nope"})])
    assert json.loads(text(only))[0]["identifier"] == "category" and text(none) == "[]"


def test_kitchen_search_builds_query(fake_nova):
    url, seen = fake_nova
    answer, = talk(url, [call(1, "kitchen_search", {
        "q": "soup", "category": ["a", "b"], "ingredient_category": ["c"], "duration_max": 45, "page": 2})])
    assert seen[0][1] == ("/api/kitchen/v1/search?q=soup&category=a&category=b&ingredient_category=c"
                          "&duration_max=45&page=2")
    assert text(answer).count("[id ") == 2


def test_kitchen_recipe_formats_steps(fake_nova):
    url, seen = fake_nova
    answer, = talk(url, [call(1, "kitchen_recipe", {"id": 7})])
    out = text(answer)
    assert "Tomato soup" in out and "4 portions" in out and "id 7 · tid 70" in out
    assert "Soup:" in out and "- 500 g Tomato" in out and "- Salt" in out
    assert out.index("1. Cook") < out.index("2. Blend.")
    assert "Cook · 100 °C · speed 1 · 10:00 · 10 g" in out
    assert "Energy: 120 kcal" in out and "**[Tomato soup](/#kitchen/recipe/7)** · 30 min" in out
    assert "![" not in out and "http" not in out  # the picture comes from kitchen_cards
    assert seen[0][1] == "/api/kitchen/v1/recipes/7"


def test_kitchen_tool_error_is_tool_error(fake_nova):
    url, _ = fake_nova
    answer, = talk(url, [call(1, "kitchen_search", {"q": "boom"})])
    assert answer["result"]["isError"] is True and text(answer) == "Kitchen is not connected."


def test_kitchen_search_limit(fake_nova):
    url, _ = fake_nova
    one, = talk(url, [call(1, "kitchen_search", {"limit": 1})])
    assert text(one).count("[id ") == 1


def test_kitchen_bad_id_is_tool_error_and_server_survives(fake_nova):
    url, seen = fake_nova
    bad, worse, good = talk(url, [call(1, "kitchen_recipe", {"id": "abc"}), call(2, "kitchen_recipe", {"id": None}),
                                  call(3, "kitchen_recipe", {"id": "7"})])
    for answer in (bad, worse):
        assert answer["result"]["isError"] is True and text(answer) == "id must be a recipe number"
    assert "Tomato soup" in text(good) and [s[1] for s in seen] == ["/api/kitchen/v1/recipes/7"]


def test_kitchen_favorites_tools(fake_nova):
    url, seen = fake_nova
    fav, add, bad = talk(url, [call(1, "kitchen_favorites", {"page": 2}),
                               call(2, "kitchen_favorite_add", {"translation_id": 70}),
                               call(3, "kitchen_favorite_add", {"translation_id": "x"})])
    assert "[id 7 · tid 70]" in text(fav) and "1 favorites" in text(fav)
    assert seen[0][1] == "/api/kitchen/v1/favorites?page=2"
    assert seen[1][:3] == ("POST", "/api/kitchen/v1/favorites", {"translation_id": 70})
    assert bad["result"]["isError"] and len(seen) == 2


def test_tools_post_to_plan_and_shopping(fake_nova):
    url, seen = fake_nova
    plan, shop, bad_slot, bad_id, bad_n = talk(url, [
        call(1, "kitchen_plan_add", {"day": "2026-11-24", "slot": "dinner", "recipe_id": 7, "servings": 4}),
        call(2, "kitchen_shopping_add", {"recipe_id": 7, "servings": 6}),
        call(3, "kitchen_plan_add", {"day": "2026-11-24", "slot": "brunch", "recipe_id": 7}),
        call(4, "kitchen_shopping_add", {"recipe_id": "x", "servings": 2}),
        call(5, "kitchen_shopping_add", {"recipe_id": 7, "servings": 0})])
    assert text(plan) == "Planned Tomato soup for 2026-11-24 (dinner), 4 servings."
    assert text(shop) == "Added 2 ingredient lines for recipe 7 to the shopping list."
    assert seen[0][:3] == ("POST", "/api/kitchen/v1/plan",
                           {"day": "2026-11-24", "slot": "dinner", "recipe_id": 7, "servings": 4})
    assert seen[1][:3] == ("POST", "/api/kitchen/v1/shopping/from-recipe", {"recipe_id": 7, "servings": 6})
    assert bad_slot["result"]["isError"] and "slot" in text(bad_slot)
    assert bad_id["result"]["isError"] and bad_n["result"]["isError"] and len(seen) == 3
    frac, = talk(url, [call(1, "kitchen_plan_add", {"day": "2026-11-24", "slot": "dinner", "recipe_id": 7,
                                                    "servings": 2.5})])
    assert frac["result"]["isError"] and len(seen) == 3


def test_kitchen_favorites_size_is_clamped(fake_nova):
    url, seen = fake_nova
    talk(url, [call(1, "kitchen_favorites", {"size": 500}), call(2, "kitchen_favorites", {"size": 0})])
    assert [s[1] for s in seen] == ["/api/kitchen/v1/favorites?size=50", "/api/kitchen/v1/favorites?size=1"]


def test_kitchen_search_source_filter(fake_nova):
    url, seen = fake_nova
    _, listed = talk(url, [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                           {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}])
    tool = {t["name"]: t for t in listed["result"]["tools"]}["kitchen_search"]
    source = tool["inputSchema"]["properties"]["source"]
    assert source["enum"] == ["official", "member"] and "official" in source["description"]
    talk(url, [call(1, "kitchen_search", {"q": "soup", "source": "official"})])
    assert seen[0][1] == "/api/kitchen/v1/search?q=soup&source=official"


CARDS_HINT = "Use kitchen_cards with the ids you pick to get the picture snippets for your answer."


def test_kitchen_search_is_compact(fake_nova):
    url, _ = fake_nova
    answer, = talk(url, [call(1, "kitchen_search", {"q": "soup"})])
    assert text(answer) == (
        "[id 7 · tid 70] Tomato soup · 30 min · easy · ★ 4.5 · official · Soups, Starters, Quick\n"
        "[id 8] Bread\n"
        "\n12 recipes (page 1 of 2)\n" + CARDS_HINT)
    assert "http" not in text(answer) and "![" not in text(answer)


def test_kitchen_favorites_are_compact(fake_nova):
    url, _ = fake_nova
    answer, = talk(url, [call(1, "kitchen_favorites", {})])
    assert text(answer) == ("[id 7 · tid 70] Tomato soup · ★ 4.0 · community\n"
                            "\n1 favorites (page 1 of 1)\n" + CARDS_HINT)
    assert "http" not in text(answer)


def test_kitchen_cards_from_the_session(fake_nova):
    url, seen = fake_nova
    _, cards, again = talk(url, [call(1, "kitchen_search", {"q": "soup"}),
                                 call(2, "kitchen_cards", {"ids": [8, 7]}),
                                 call(3, "kitchen_cards", {"ids": ["7"]})])
    assert text(cards) == "**Bread**\n\n" + MD7 and "isError" not in cards["result"]
    assert text(again) == MD7
    assert [s[1] for s in seen] == ["/api/kitchen/v1/search?q=soup"]  # no extra calls


def test_kitchen_cards_after_a_recipe_and_by_fallback(fake_nova):
    url, seen = fake_nova
    _, from_recipe, fallback = talk(url, [call(1, "kitchen_recipe", {"id": 7}), call(2, "kitchen_cards", {"ids": [7]}),
                                          call(3, "kitchen_cards", {"ids": [9]})])
    assert text(from_recipe) == MD7 and text(fallback) == MD9
    assert [s[1] for s in seen] == ["/api/kitchen/v1/recipes/7", "/api/kitchen/v1/recipes/9"]


def test_kitchen_cards_bad_ids_are_tool_errors(fake_nova):
    url, seen = fake_nova
    answers = talk(url, [call(1, "kitchen_cards", {"ids": list(range(1, 12))}),
                         call(2, "kitchen_cards", {"ids": []}),
                         call(3, "kitchen_cards", {"ids": ["x"]}),
                         call(4, "kitchen_cards", {"ids": 7}),
                         call(5, "kitchen_cards", {}),
                         call(6, "kitchen_cards", {"ids": [0, True]})])
    for answer in answers:
        assert answer["result"]["isError"] is True and "1 to 10 recipe ids" in text(answer)
    assert seen == []
    missing, good = talk(url, [call(1, "kitchen_cards", {"ids": [9, 5]}), call(2, "kitchen_cards", {"ids": [9]})])
    assert missing["result"]["isError"] is True
    assert MD9 in text(missing) and "Recipe 5: no" in text(missing)
    assert text(good) == MD9 and "isError" not in good["result"]


def test_kitchen_cards_tool_is_listed(fake_nova):
    url, _ = fake_nova
    _, listed = talk(url, [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                           {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}])
    tools = {t["name"]: t for t in listed["result"]["tools"]}
    ids = tools["kitchen_cards"]["inputSchema"]["properties"]["ids"]
    assert tools["kitchen_cards"]["inputSchema"]["required"] == ["ids"]
    assert (ids["type"], ids["items"]["type"], ids["minItems"], ids["maxItems"]) == ("array", "integer", 1, 10)
    assert "kitchen_cards" in tools["kitchen_search"]["description"]
    assert "kitchen_cards" in tools["kitchen_favorites"]["description"]


def test_memory_tools_are_the_cores_own():
    import importlib.util
    from nova.memapi import TOOLS
    spec = importlib.util.spec_from_file_location("nova_mcp", Path(__file__).parents[1] / "bin" / "nova-mcp.py")
    mcp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp)
    assert mcp.MEMORY_TOOLS == TOOLS and all(t in mcp.TOOLS for t in TOOLS)


def test_a_memory_tool_calls_novas_memory(fake_nova):
    url, seen = fake_nova
    answer, = talk(url, [call(1, "memory_store", {"content": "uv over pip", "tags": ["preference"]})])
    assert text(answer) == "Stored with id: m-1 (uv over pip)"
    method, path, body, token = seen[0]
    assert (method, path, token) == ("POST", "/api/memory/mcp", "test-token")
    assert body["params"] == {"name": "memory_store", "arguments": {"content": "uv over pip", "tags": ["preference"]}}
