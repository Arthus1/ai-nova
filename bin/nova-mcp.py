#!/usr/bin/env python3
"""NOVA's MCP server for agents: the Home, skill, kitchen and media tools (stdio, standard library only).

23 tools: 5 memory tools, 5 skill tools, 3 Home tools, 8 kitchen tools for meal suggestions and 2 for the player. All of them call
NOVA's REST routes with NOVA's token ($NOVA_TOKEN, else NOVA's token file <data_dir>/secret). `initialize` and `tools/list` are answered here, so
the server starts even while NOVA restarts; a tool call while NOVA is down is a tool error.

Registered as MCP server `nova` with every installed agent by `uv run nova agents install mcp` (agentsetup.py):
  {"command": "python3", "args": ["/home/<user>/projects/nova/bin/nova-mcp.py"]}
"""
import json
import os
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

NOVA_URL = os.environ.get("NOVA_URL", "http://127.0.0.1:4700").rstrip("/")
TIMEOUT_S = 30
PLAY_TIMEOUT_S = 75  # a play is a search (20 s at most) and a load (30 s at most)

SERVER_INFO = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
               "serverInfo": {"name": "nova", "version": "1.0.0"}}


def _schema(properties: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": properties, "required": required}


_S = {"type": "string"}
MAX_CARDS = 10
CARDS_HINT = "Use kitchen_cards with the ids you pick to get the picture snippets for your answer."
SOURCE_LABEL = {"official": "official", "member": "community"}

# id -> markdown snippet of every recipe this process has seen (one agent session); kitchen_cards reads it
_snippets: dict[int, str] = {}
_DOMAIN = {"type": "string", "description": "Optional domain folder (e.g. le-team) when skill is nested"}

TOOLS = [
    {"name": "skill_create",
     "description": "Create a new skill from proven experience. Skills are reusable procedures — create when: complex "
                    "task succeeded (5+ tool calls), errors overcome, user-corrected approach worked. Content must be "
                    "full SKILL.md text with YAML frontmatter (name, description required) and markdown body with "
                    "sections: When to Use, Prerequisites, Procedure, Pitfalls, Verification.",
     "inputSchema": _schema({
         "name": {**_S, "description": "Skill name (lowercase, hyphens/underscores, max 64 chars)"},
         "domain": {**_S, "description": "Grouping, stored as `domain:` in SKILL.md (e.g. 'dev-tools', 'home'). "
                                         "Defaults to 'user-created'"},
         "content": {**_S, "description": "Full SKILL.md content: YAML frontmatter (---name, description---) + "
                                          "markdown body"},
     }, ["name", "content"])},
    {"name": "skill_patch",
     "description": "Patch an existing skill with targeted find-and-replace. Use when a loaded skill had "
                    "wrong/incomplete instructions. Patch immediately — don't wait to be asked.",
     "inputSchema": _schema({
         "name": {**_S, "description": "Name of the skill to patch"}, "domain": _DOMAIN,
         "old_string": {**_S, "description": "Text to find in SKILL.md (must be unique)"},
         "new_string": {**_S, "description": "Replacement text"},
     }, ["name", "old_string", "new_string"])},
    {"name": "skill_edit",
     "description": "Full rewrite of a skill's SKILL.md. Use only for major overhauls — prefer skill_patch for "
                    "targeted fixes.",
     "inputSchema": _schema({
         "name": {**_S, "description": "Name of the skill to edit"}, "domain": _DOMAIN,
         "content": {**_S, "description": "Complete new SKILL.md content (frontmatter + body)"},
     }, ["name", "content"])},
    {"name": "skill_write_file",
     "description": "Write an auxiliary file (scripts/, references/, templates/, assets/) for an installed skill via "
                    "the manage API security gate.",
     "inputSchema": _schema({
         "name": {**_S, "description": "Skill name from SKILL.md frontmatter"}, "domain": _DOMAIN,
         "file_path": {**_S, "description": "Relative path under the skill dir, e.g. scripts/foo.sh"},
         "file_content": {**_S, "description": "Full file content to write"},
     }, ["name", "file_path", "file_content"])},
    {"name": "skill_delete",
     "description": "Stage a skill for deletion (archives it). Confirm with the user before calling.",
     "inputSchema": _schema({"name": {**_S, "description": "Name of the skill to delete"}}, ["name"])},
    {"name": "home_list_devices",
     "description": "List the user's smart-home devices and sensors from Home Assistant (lights, switches, climate, "
                    "covers, media players, locks, sensors…) with their room, current state, and whether they can be "
                    "controlled. Filter by area (room name, e.g. \"Kitchen\") and/or domain (e.g. \"light\"). Call "
                    "this before controlling anything so you use exact entity_ids.",
     "inputSchema": _schema({
         "area": {**_S, "description": "Room/area name, case-insensitive"},
         "domain": {**_S, "description": "Entity domain such as light, switch, climate, cover, sensor"},
     }, [])},
    {"name": "home_get_state",
     "description": "Get the full current state and attributes of one Home Assistant entity (e.g. brightness, "
                    "temperature setpoint, media title).",
     "inputSchema": _schema({"entity_id": {**_S, "description": "Exact entity_id, e.g. light.kitchen_lights"}},
                            ["entity_id"])},
    {"name": "home_control",
     "description": "Control ONE Home Assistant device by calling a service on it, e.g. light.turn_on with data "
                    "{brightness_pct: 40} → entity_id \"light.kitchen_lights\", service \"turn_on\". Common services: "
                    "turn_on, turn_off, toggle; climate: set_temperature {temperature}; cover: open_cover/close_cover; "
                    "media_player: media_play_pause, volume_set {volume_level}; scene/script: turn_on. Locks, alarms, "
                    "sirens and garage/door covers are security-sensitive: first ask the user, and only after they "
                    "explicitly agree call again with confirm: true. Every call is logged on NOVA's Home page.",
     "inputSchema": _schema({
         "entity_id": {**_S, "description": "Exact entity_id from home_list_devices"},
         "service": {**_S, "description": "Service name without domain, e.g. turn_on"},
         "data": {"type": "object", "additionalProperties": True,
                  "description": "Service data, e.g. {\"brightness_pct\": 40}"},
         "confirm": {"type": "boolean",
                     "description": "Only true after the user explicitly confirmed a security-sensitive action"},
     }, ["entity_id", "service"])},
    {"name": "kitchen_filters",
     "description": "List the Monsieur Cuisine recipe filter groups (categories, ingredient categories, complexity…) "
                    "with their option ids. Call this once per run to map words like \"vegetarian\" or \"dessert\" "
                    "to the category ids that kitchen_search expects. Optional `group` returns just that group.",
     "inputSchema": _schema({"group": {**_S, "description": "Filter group identifier, e.g. category"}}, [])},
    {"name": "kitchen_search",
     "description": "Search Monsieur Cuisine recipes. Returns one compact line per recipe: `[id N · tid M] name · "
                    "time · difficulty · ★ rating · official|community · categories` (the recipe id, and the "
                    "translation id kitchen_favorite_add needs), then the total and page. No pictures here: for "
                    "your answer, call kitchen_cards with the ids you pick to get their `markdown` snippets "
                    "(picture and title link). Pass source \"official\" when the owner asks for "
                    "official/Lidl/Monsieur Cuisine recipes, not community ones. Use at most ~5 searches per run. "
                    "The device defaults server-side.",
     "inputSchema": _schema({
         "q": {**_S, "description": "Free-text search"},
         "category": {"type": "array", "items": _S, "description": "Category ids from kitchen_filters"},
         "ingredient_category": {"type": "array", "items": _S, "description": "Ingredient category ids"},
         "complexity": {**_S, "description": "Complexity id from kitchen_filters"},
         "duration_max": {"type": "integer", "description": "Maximum total time in minutes"},
         "rating_min": {"type": "number", "description": "Minimum rating"},
         "media": {**_S, "description": "Media filter id from kitchen_filters"},
         "source": {"type": "string", "enum": ["official", "member"],
                    "description": "\"official\" for Monsieur Cuisine's own recipes, \"member\" for community ones. "
                                   "Use \"official\" when the owner asks for official/Lidl/Monsieur Cuisine "
                                   "recipes, not community ones."},
         "device": {**_S, "description": "Device type id (defaults to the owner's device)"},
         "page": {"type": "integer", "description": "Result page, 1-based"},
         "limit": {"type": "integer", "description": "Recipes to show from the page (default 6, max 10)"},
     }, [])},
    {"name": "kitchen_favorites",
     "description": "List the owner's favorite (bookmarked) Monsieur Cuisine recipes, newest first, one compact "
                    "`[id N · tid M] name · time · …` line each (recipe id and translation id). For your answer, "
                    "call kitchen_cards with the ids you pick to get their picture snippets. Fails with a login "
                    "message when the Lidl session has expired.",
     "inputSchema": _schema({"page": {"type": "integer", "description": "Result page, 1-based"},
                             "size": {"type": "integer", "description": "Favorites per page (default 20, 1 to 50)"}}, [])},
    {"name": "kitchen_favorite_add",
     "description": "Add a recipe to the owner's Monsieur Cuisine favorites. Pass the recipe's `tid` (the "
                    "`tid M` in kitchen_search or kitchen_recipe output) as `translation_id`, never its `id`.",
     "inputSchema": _schema({"translation_id": {"type": "integer",
                                                "description": "The recipe's tid from kitchen_search or kitchen_recipe"}},
                            ["translation_id"])},
    {"name": "kitchen_plan_add",
     "description": "Put a Monsieur Cuisine recipe on the owner's weekly meal plan (NOVA-local; nothing is sent to Lidl).",
     "inputSchema": _schema({
         "day": {**_S, "description": "Date as YYYY-MM-DD"},
         "slot": {"type": "string", "enum": ["breakfast", "lunch", "dinner", "snack"]},
         "recipe_id": {"type": "integer", "description": "Recipe id from kitchen_search"},
         "servings": {"type": "integer", "description": "Portions to cook (default 2)"},
     }, ["day", "slot", "recipe_id"])},
    {"name": "kitchen_shopping_add",
     "description": "Add a recipe's ingredients, scaled to `servings` portions, to the owner's shopping list "
                    "(NOVA-local). Same ingredient and unit are merged into one line.",
     "inputSchema": _schema({"recipe_id": {"type": "integer", "description": "Recipe id from kitchen_search"},
                             "servings": {"type": "number", "description": "Target number of portions"}},
                            ["recipe_id", "servings"])},
    {"name": "kitchen_recipe",
     "description": "Full Monsieur Cuisine recipe as text: the name, an `id N · tid M` line (the tid is what "
                    "kitchen_favorite_add takes), servings, description, ingredients by group, numbered steps with "
                    "the device settings (mode, temperature, speed, time, weight), tips, nutrients and the "
                    "title line. The picture snippet comes from kitchen_cards.",
     "inputSchema": _schema({"id": {"type": "integer", "description": "Recipe id from kitchen_search"}}, ["id"])},
    {"name": "kitchen_cards",
     "description": "The ready `markdown` snippet (picture, title link, time, difficulty, rating) for each recipe id, "
                    "separated by a blank line. Call it once with the ids you picked from kitchen_search or "
                    "kitchen_favorites, and put the snippets unchanged in your answer so the pictures show.",
     "inputSchema": _schema({"ids": {"type": "array", "items": {"type": "integer"}, "minItems": 1,
                                     "maxItems": MAX_CARDS, "description": "Recipe ids (1 to 10)"}}, ["ids"])},
    {"name": "media_play",
     "description": "Play the top YouTube result for a search on the machine NOVA runs on (sound only unless `video` "
                    "is true). Use this whenever the owner asks to play music or a video; never start mpv or yt-dlp "
                    "from the shell. Answers with the title that really started, or says plainly why nothing plays.",
     "inputSchema": _schema({
         "query": {**_S, "description": "What to search for: an artist, a song, a video (200 characters at most)"},
         "video": {"type": "boolean", "description": "true to open a video window; default false (sound only)"},
     }, ["query"])},
    {"name": "media_control",
     "description": "Control what NOVA's player is playing: pause, resume, stop, next or previous (among the results "
                    "of the last search), volume (with `value` 0-100), or status (what is playing now).",
     "inputSchema": _schema({
         "action": {**_S, "enum": ["pause", "resume", "stop", "next", "previous", "volume", "status"]},
         "value": {"type": "integer", "minimum": 0, "maximum": 100, "description": "The volume, for action volume"},
     }, ["action"])},
]


# NOVA's memory tools, the same names and inputs as nova.memapi.TOOLS (a test keeps them equal). They call
# /api/memory/mcp, so NOVA's memory store answers exactly as for any other MCP client.
MEMORY_TOOLS = [{'name': 'memory_store',
  'description': 'Store a conclusion, preference, or observation in persistent memory.',
  'inputSchema': {'type': 'object',
                  'properties': {'content': {'type': 'string', 'description': 'The fact or observation to store'},
                                 'tags': {'type': 'array',
                                          'items': {'type': 'string'},
                                          'description': 'Topic tags'},
                                 'session_id': {'type': 'string', 'description': 'Optional session ID'}},
                  'required': ['content']}},
 {'name': 'memory_search',
  'description': 'Search persistent memory using full-text search.',
  'inputSchema': {'type': 'object',
                  'properties': {'query': {'type': 'string', 'description': 'Search query'},
                                 'limit': {'type': 'number', 'description': 'Max results (default 10)'}},
                  'required': ['query']}},
 {'name': 'memory_get_user_model',
  'description': 'Get a synthesized snapshot of what is known about the user.',
  'inputSchema': {'type': 'object', 'properties': {}}},
 {'name': 'memory_batch',
  'description': 'Atomic batch of memory operations. Use to free space and add new facts in one call when near '
                 'budget.',
  'inputSchema': {'type': 'object',
                  'properties': {'operations': {'type': 'array',
                                                'items': {'type': 'object',
                                                          'properties': {'action': {'type': 'string',
                                                                                    'enum': ['store', 'delete'],
                                                                                    'description': 'store or '
                                                                                                   'delete'},
                                                                         'id': {'type': 'string',
                                                                                'description': 'ID of entry to '
                                                                                               'delete (required '
                                                                                               'for delete)'},
                                                                         'content': {'type': 'string',
                                                                                     'description': 'Content to '
                                                                                                    'store '
                                                                                                    '(required '
                                                                                                    'for store)'},
                                                                         'tags': {'type': 'array',
                                                                                  'items': {'type': 'string'},
                                                                                  'description': 'Tags for store'},
                                                                         'session_id': {'type': 'string',
                                                                                        'description': 'Optional '
                                                                                                       'session '
                                                                                                       'ID for '
                                                                                                       'store'}},
                                                          'required': ['action']},
                                                'description': 'Array of operations to execute atomically'}},
                  'required': ['operations']}},
 {'name': 'memory_delete',
  'description': 'Delete a memory entry by ID.',
  'inputSchema': {'type': 'object',
                  'properties': {'id': {'type': 'string', 'description': 'ID of the memory entry to delete'}},
                  'required': ['id']}}]
TOOLS += MEMORY_TOOLS


class NovaDown(Exception):
    pass


def _config() -> dict:
    """nova.toml ($NOVA_CONFIG, else ~/.config/nova/nova.toml); empty when it is missing or unreadable."""
    config = Path(os.environ.get("NOVA_CONFIG") or Path.home() / ".config" / "nova" / "nova.toml")
    try:
        with config.open("rb") as handle:
            return tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _token_file() -> Path:
    """NOVA's token file: <[server] data_dir, else ~/.local/share/nova>/secret."""
    data_dir = _config().get("server", {}).get("data_dir") or Path.home() / ".local" / "share" / "nova"
    return Path(data_dir).expanduser() / "secret"


def _tools() -> list[dict]:
    """TOOLS without the home_* / kitchen_* tools of a module that is off ([home] / [kitchen] enabled = false)."""
    raw = _config()
    off = tuple(f"{m}_" for m in ("home", "kitchen") if raw.get(m, {}).get("enabled", True) is False)
    return [t for t in TOOLS if not t["name"].startswith(off)]


def _token() -> str:
    if os.environ.get("NOVA_TOKEN"):
        return os.environ["NOVA_TOKEN"]
    try:
        return _token_file().read_text().strip()
    except OSError:
        return ""


def _request(method: str, path: str, body: dict | None = None, timeout: float = TIMEOUT_S) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{NOVA_URL}{path}", data=data, method=method,
                                 headers={"X-Nova-Token": _token(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        raise NovaDown(f"NOVA did not answer at {NOVA_URL} ({type(exc).__name__}). Is nova.service running?") from exc
    try:
        answer = json.loads(raw or b"{}")
    except ValueError:
        answer = {"error": raw[:200].decode(errors="replace")}
    return status, answer if isinstance(answer, dict) else {"value": answer}


def _text(value, error: bool = False) -> dict:
    out = {"content": [{"type": "text", "text": value if isinstance(value, str) else json.dumps(value, indent=2)}]}
    if error:
        out["isError"] = True
    return out


def _skill(action: str, args: dict, fallback: str) -> dict:
    body = {"action": action, **{k: v for k, v in args.items() if v is not None}}
    status, answer = _request("POST", "/api/skills/manage", body)
    if status >= 400 or not answer.get("success"):
        return _text(answer.get("error") or f"Skill {action} failed (HTTP {status})", error=True)
    return _text(answer.get("message") or fallback)


def _clock(seconds) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def _device_line(device: dict) -> str:
    parts = [device.get("mode")]
    if device.get("temperature") is not None:
        parts.append(f"{device['temperature']} °C")
    if device.get("speed") is not None:
        parts.append(f"speed {device['speed']}")
    if device.get("time_s"):
        parts.append(_clock(device["time_s"]))
    if device.get("weight") is not None:
        parts.append(f"{device['weight']} g")
    if device.get("reverse"):
        parts.append("reverse")
    if device.get("turbo"):
        parts.append("turbo")
    return " · ".join(str(p) for p in parts if p)


def _num(value) -> str:
    return f"{value:g}" if isinstance(value, (int, float)) else str(value)


def _ids(r: dict) -> str:
    """`id N · tid M`: the recipe id, and the translation id that kitchen_favorite_add takes (left out when unknown)."""
    tid = r.get("translation_id")
    return f"id {r.get('id')}" + (f" · tid {tid}" if tid is not None else "")


def _remember(recipes) -> None:
    for r in recipes:
        if isinstance(r, dict) and isinstance(r.get("id"), int) and r.get("markdown"):
            _snippets[r["id"]] = r["markdown"]


def _compact(r: dict) -> str:
    """`[id N · tid M] Name · 25 min · łatwe · ★ 4.6 · official · Cat, Cat`: no picture, no links."""
    parts = [r.get("name") or f"Recipe {r.get('id')}"]
    if r.get("duration_min") is not None:
        parts.append(f"{r['duration_min']} min")
    if r.get("complexity"):
        parts.append(str(r["complexity"]))
    if isinstance(r.get("rating"), (int, float)):
        parts.append(f"★ {r['rating']:.1f}")
    if r.get("source"):
        parts.append(SOURCE_LABEL.get(r["source"], str(r["source"])))
    if cats := [str(c) for c in r.get("categories") or [] if c][:3]:
        parts.append(", ".join(cats))
    return f"[{_ids(r)}] " + " · ".join(parts)


def _compact_list(recipes: list, head: str) -> dict:
    if not recipes:
        return _text(head)
    return _text("\n".join(_compact(r) for r in recipes) + f"\n\n{head}\n{CARDS_HINT}")


def _without_picture(markdown: str) -> str:
    """The snippet's title line: the picture line (an image URL) goes; kitchen_cards gives it back."""
    first, _, rest = markdown.partition("\n")
    return rest if first.lstrip().startswith(("![", "[![")) else markdown


def _kitchen_cards(args: dict) -> dict:
    ids = args.get("ids")
    if isinstance(ids, list):
        ids = [int(i) if isinstance(i, str) and i.isdigit() else i for i in ids]
    if (not isinstance(ids, list) or not 1 <= len(ids) <= MAX_CARDS
            or any(isinstance(i, bool) or not isinstance(i, int) or i < 1 for i in ids)):
        return _text(f"ids must be a list of 1 to {MAX_CARDS} recipe ids", error=True)
    out, failed = [], False
    for rid in dict.fromkeys(ids):
        if rid not in _snippets:
            status, answer = _request("GET", f"/api/kitchen/v1/recipes/{rid}")
            if status >= 400 or not answer.get("markdown"):
                failed = True
                out.append(f"Recipe {rid}: {answer.get('error') or f'no snippet (HTTP {status})'}")
                continue
            _remember([answer])
        out.append(_snippets[rid])
    return _text("\n\n".join(out), error=failed)


def _kitchen_recipe_text(r: dict) -> str:
    servings = r.get("servings") or []
    serving = next((s for s in servings if s.get("id") == r.get("default_serving_id")), servings[0] if servings else {})
    head = [r.get("name") or f"Recipe {r.get('id')}", _ids(r)]
    if serving.get("amount"):
        head.append(f"Servings: {_num(serving['amount'])} {serving.get('unit') or ''}".rstrip())
    out = ["\n".join(head)]
    if r.get("description"):
        out.append(r["description"])
    for group in serving.get("ingredient_groups") or []:
        lines = [f"{group['name']}:"] if group.get("name") else ["Ingredients:"]
        for ing in group.get("ingredients") or []:
            qty = " ".join(str(x) for x in (_num(ing["amount"]) if ing.get("amount") is not None else None,
                                            ing.get("unit")) if x)
            lines.append("- " + " ".join(x for x in (qty, ing.get("name")) if x))
        out.append("\n".join(lines))
    steps = []
    for step in sorted(serving.get("steps") or [], key=lambda s: s.get("order") or 0):
        line = f"{step.get('order')}. " + " ".join(x for x in (step.get("title"), step.get("text")) if x)
        if device := _device_line(step.get("device") or {}):
            line += f"\n   [{device}]"
        steps.append(line)
    if steps:
        out.append("Steps:\n" + "\n".join(steps))
    if r.get("tips"):
        out.append(f"Tips: {r['tips']}")
    if r.get("nutrients"):
        out.append("Nutrients: " + "; ".join(f"{n['name']}: {_num(n['amount'])} {n.get('unit') or ''}".rstrip()
                                             for n in r["nutrients"]))
    if r.get("markdown"):
        out.append(_without_picture(r["markdown"]))
    return "\n\n".join(out)


def _kitchen_account(name: str, args: dict) -> dict:
    if name == "kitchen_favorite_add":
        tid = args.get("translation_id")
        if isinstance(tid, str) and tid.isdigit():
            tid = int(tid)
        if isinstance(tid, bool) or not isinstance(tid, int) or tid < 1:
            return _text("translation_id must be a recipe translation number", error=True)
        status, answer = _request("POST", "/api/kitchen/v1/favorites", {"translation_id": tid})
        if status >= 400:
            return _text(answer.get("error") or f"Kitchen request failed (HTTP {status})", error=True)
        return _text(f"Added translation {tid} to the favorites.")
    query = {k: int(args[k]) for k in ("page", "size") if isinstance(args.get(k), int) and not isinstance(args.get(k), bool)}
    if "size" in query:
        query["size"] = min(max(query["size"], 1), 50)
    status, answer = _request("GET", "/api/kitchen/v1/favorites?" + urllib.parse.urlencode(query))
    if status >= 400:
        return _text(answer.get("error") or f"Kitchen request failed (HTTP {status})", error=True)
    recipes = answer.get("recipes") or []
    _remember(recipes)
    head = f"{answer.get('total', len(recipes))} favorites (page {answer.get('page', 1)} of {answer.get('total_pages', 1)})"
    return _compact_list(recipes, head)


def _kitchen_plan(name: str, args: dict) -> dict:
    rid = args.get("recipe_id")
    if isinstance(rid, str) and rid.isdigit():
        rid = int(rid)
    if isinstance(rid, bool) or not isinstance(rid, int) or rid < 1:
        return _text("recipe_id must be a recipe number", error=True)
    servings = args.get("servings")
    if isinstance(servings, str):
        try:
            servings = float(servings)
        except ValueError:
            servings = None
    if name == "kitchen_plan_add":
        servings = 2 if servings is None else servings
        if (isinstance(servings, bool) or not isinstance(servings, (int, float)) or servings < 1
                or int(servings) != servings):
            return _text("servings must be a whole number of portions", error=True)
        body = {"day": args.get("day"), "slot": args.get("slot"), "recipe_id": rid, "servings": int(servings)}
        status, answer = _request("POST", "/api/kitchen/v1/plan", body)
        if status >= 400:
            return _text(answer.get("error") or f"Kitchen request failed (HTTP {status})", error=True)
        return _text(f"Planned {answer.get('name')} for {answer.get('day')} ({answer.get('slot')}), "
                     f"{answer.get('servings')} servings.")
    if isinstance(servings, bool) or not isinstance(servings, (int, float)) or servings <= 0:
        return _text("servings must be a number of portions above 0", error=True)
    status, answer = _request("POST", "/api/kitchen/v1/shopping/from-recipe", {"recipe_id": rid, "servings": servings})
    if status >= 400:
        return _text(answer.get("error") or f"Kitchen request failed (HTTP {status})", error=True)
    return _text(f"Added {len(answer.get('items') or [])} ingredient lines for recipe {rid} to the shopping list.")


def _kitchen(name: str, args: dict) -> dict:
    if name == "kitchen_filters":
        path = "/api/kitchen/v1/filters"
    elif name == "kitchen_recipe":
        rid = args.get("id")
        if isinstance(rid, str) and rid.isdigit():
            rid = int(rid)
        if isinstance(rid, bool) or not isinstance(rid, int) or rid < 1:
            return _text("id must be a recipe number", error=True)
        path = f"/api/kitchen/v1/recipes/{rid}"
    else:
        pairs = [("q", args.get("q"))]
        for key in ("category", "ingredient_category"):
            vals = args.get(key) or []
            pairs += [(key, v) for v in ([vals] if isinstance(vals, str) else vals)]
        pairs += [(k, args.get(k)) for k in ("complexity", "duration_max", "rating_min", "media", "source", "device", "page")]
        path = "/api/kitchen/v1/search?" + urllib.parse.urlencode([(k, v) for k, v in pairs if v not in (None, "")])
    status, answer = _request("GET", path)
    if status >= 400:
        return _text(answer.get("error") or f"Kitchen request failed (HTTP {status})", error=True)
    if name == "kitchen_filters":
        groups = answer.get("filters") or answer.get("value") or []
        if args.get("group"):
            groups = [g for g in groups if g.get("identifier") == args["group"]]
        return _text(json.dumps([{"identifier": g.get("identifier"), "name": g.get("name"), "type": g.get("type"),
                       "options": [{"id": o.get("identifier"), "name": o.get("name")} for o in g.get("options") or []]}
                      for g in groups], separators=(",", ":")))
    if name == "kitchen_recipe":
        _remember([answer])
        return _text(_kitchen_recipe_text(answer))
    try:
        limit = min(max(int(args.get("limit") or 6), 1), 10)
    except (TypeError, ValueError):
        limit = 6
    recipes = answer.get("recipes") or []
    _remember(recipes)
    head = f"{answer.get('total', len(recipes))} recipes (page {answer.get('page', 1)} of {answer.get('total_pages', 1)})"
    return _compact_list(recipes[:limit], head)


def _media(name: str, args: dict) -> dict:
    if name == "media_play":
        body = {"action": "play", "words": args.get("query"), "video": args.get("video") is True}
        status, answer = _request("POST", "/api/player", body, PLAY_TIMEOUT_S)
    elif args.get("action") == "status":
        status, answer = _request("GET", "/api/player")
        if status < 400 and answer.get("state") in ("playing", "paused", "loading"):
            answer["answer"] = f"{answer['state'].capitalize()}: {answer.get('title')}. Volume {answer.get('volume')}."
        elif status < 400:
            answer["answer"] = "Nothing is playing."
    else:
        body = {"action": args.get("action"), **({"value": args["value"]} if "value" in args else {})}
        status, answer = _request("POST", "/api/player", body, PLAY_TIMEOUT_S)
    if status >= 400:
        return _text(f"Not done: {answer.get('error') or status}", error=True)
    return _text(str(answer.get("answer") or answer.get("state")))


def _memory(name: str, args: dict) -> dict:
    status, answer = _request("POST", "/api/memory/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                         "params": {"name": name, "arguments": args}})
    if status == 200 and isinstance(answer.get("result"), dict):
        return answer["result"]
    reason = (answer.get("error") or {}).get("message") if isinstance(answer.get("error"), dict) else answer.get("error")
    return _text(f"NOVA's memory refused ({status}): {reason or answer}", error=True)


def call_tool(name: str, args: dict) -> dict:
    if name not in {t["name"] for t in _tools()}:
        raise KeyError(name)
    if name.startswith("memory_"):
        return _memory(name, args)
    if name in ("media_play", "media_control"):
        return _media(name, args)
    if name == "kitchen_cards":
        return _kitchen_cards(args)
    if name in ("kitchen_favorites", "kitchen_favorite_add"):
        return _kitchen_account(name, args)
    if name in ("kitchen_plan_add", "kitchen_shopping_add"):
        return _kitchen_plan(name, args)
    if name in ("kitchen_filters", "kitchen_search", "kitchen_recipe"):
        return _kitchen(name, args)
    if name == "skill_create":
        return _skill("create", args, "Skill created.")
    if name == "skill_patch":
        return _skill("patch", args, "Skill patched.")
    if name == "skill_edit":
        return _skill("edit", args, "Skill updated.")
    if name == "skill_write_file":
        return _skill("write_file", args, f"Wrote {args.get('file_path')}")
    if name == "skill_delete":
        return _skill("delete", {"name": args.get("name")}, "Deletion staged.")
    if name in ("home_list_devices", "home_get_state"):
        query = {"compact": "1"}
        if name == "home_get_state":
            query = {"entity_id": str(args.get("entity_id") or "")}
        else:
            query.update({k: str(args[k]) for k in ("area", "domain") if args.get(k)})
        status, answer = _request("GET", "/api/home/entities?" + urllib.parse.urlencode(query))
        if status >= 400:
            return _text(f"Home Assistant unavailable: {answer.get('error') or status}")
        found = answer.get("entities") or []
        if name == "home_get_state":
            return _text(found[0] if found else f"No entity {args.get('entity_id')}")
        return _text(found)
    if name == "home_control":
        status, answer = _request("POST", "/api/home/action", {
            "entity_id": args.get("entity_id"), "service": args.get("service"), "data": args.get("data"),
            "confirm": args.get("confirm") is True, "actor": "agent",
            "run_id": os.environ.get("NOVA_RUN_ID") or None})
        if status >= 400:
            return _text(f"Not done: {answer.get('error') or status}")
        state = f' → state now "{answer["state"]}"' if answer.get("state") else ""
        return _text(f"Done: {args.get('entity_id')} {args.get('service')}{state}")
    raise KeyError(name)


def _send(message: dict) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict) or "id" not in msg:
            continue  # a notification: no answer
        method, msg_id = msg.get("method", ""), msg["id"]
        if method == "initialize":
            _send({"jsonrpc": "2.0", "id": msg_id, "result": SERVER_INFO})
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": _tools()}})
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        elif method == "tools/call":
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            try:
                result = call_tool(str(params.get("name") or ""), args)
            except KeyError:
                _send({"jsonrpc": "2.0", "id": msg_id,
                       "error": {"code": -32602, "message": f"Unknown tool: {params.get('name')}"}})
                continue
            except NovaDown as exc:
                result = _text(str(exc), error=True)
            except Exception as exc:  # never let one bad call kill the server
                result = _text(f"Tool failed: {type(exc).__name__}", error=True)
            _send({"jsonrpc": "2.0", "id": msg_id, "result": result})
        else:
            _send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})


if __name__ == "__main__":
    main()
