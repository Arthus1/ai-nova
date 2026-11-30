"""`nova kitchen capture`: the owner runs it once to record real response shapes as test fixtures.

At most 6 read-only calls, 1.5 s apart. Personal data is scrubbed before anything is written; the
printed summary lists file names only, never values.
"""
import asyncio
import json
import os
import re
import urllib.parse
from pathlib import Path

from .config import REPO_ROOT, Config
from .kitchen import BASE_URL, Kitchen
from .kitchenhttp import KitchenError
from .net import Outbound

CAPTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "kitchen" / "captured"
SENSITIVE = re.compile(r"email|phone|address|token", re.I)
PERSON_KEYS = {"user", "author", "owner", "profile", "me"}
KEEP_IN_PERSON = {"language", "locale", "country"}
GAP_S = 1.5


def scrub_personal(obj, _person: bool = False):
    """A scrubbed copy. Every key named like email, phone, address or token is replaced anywhere, whatever its
    value (a list or dict goes whole); inside a
    person object (user, author, owner, profile, me, or anything passed with `_person=True`) every scalar
    is replaced except language, locale and country."""
    if isinstance(obj, list):
        return [scrub_personal(x, _person) for x in obj]
    if not isinstance(obj, dict):
        return obj
    out = {}
    for key, value in obj.items():
        scalar = not isinstance(value, (dict, list))
        if SENSITIVE.search(key):  # the whole value, list or dict included: no street or city survives
            out[key] = None if value is None else "<scrubbed>"
        elif scalar and value is not None and _person and key not in KEEP_IN_PERSON:
            out[key] = {"id": 0}.get(key, "<scrubbed>")
        else:
            out[key] = scrub_personal(value, _person or (key in PERSON_KEYS and isinstance(value, dict)))
    return out


async def _guide(kitchen: Kitchen) -> dict:
    cookies = kitchen.session.cookies()
    lang = kitchen.cfg.kitchen_language
    headers = kitchen._account_headers(cookies, "create-recipe")
    headers["Content-Type"] = "application/x-www-form-urlencoded"
    r = await kitchen.account_request(
        "POST", BASE_URL + "/wp-admin/admin-ajax.php", context="creation guide", timeout=15,
        content=urllib.parse.urlencode({"action": "load_recipe_post"}), headers=headers)
    if r.status_code != 200:
        raise KitchenError(502, f"creation guide failed ({r.status_code})")
    return r.json()


async def capture(cfg: Config, *, outbound: Outbound | None = None, out_dir: Path = CAPTURE_DIR,
                  sleep=asyncio.sleep, say=print) -> list[str]:
    from .store import open_db
    outbound = outbound or Outbound()
    kitchen = Kitchen(cfg, outbound, open_db(cfg.db_path))
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    out_dir.chmod(0o700)  # also when it already existed, or the umask narrowed mkdir
    written: list[str] = []
    state: dict = {}

    async def save(name: str, call) -> None:
        if state.get("started"):
            await sleep(GAP_S)
        state["started"], state["last"] = True, None
        try:
            data = await call()
        except KitchenError as exc:
            say(f"skipped {name}: {exc.message}")
            return
        scrubbed = scrub_personal(data)
        if name == "proxy-users.json" and isinstance(data.get("data"), dict):
            scrubbed["data"] = scrub_personal(data["data"], True)  # the whole users payload is the person
        path = out_dir / name
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)  # an older capture file keeps its mode otherwise
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(scrubbed, ensure_ascii=False, indent=1))
        written.append(name)
        state["last"] = data

    await save("proxy-users.json", lambda: kitchen.proxy("api/v1/users", "GET"))
    await save("proxy-bookmarks-page-1.json", lambda: kitchen.proxy(
        "api/v2/bookmarks/recipe/details/page/1/size/20?sortBy[0][field]=date&sortBy[0][direction]=DESC", "GET"))
    await save("proxy-my-recipes.json", lambda: kitchen.proxy("api/v3/auth/user/recipes?page=1&size=20", "GET"))
    recipes = ((state.get("last") or {}).get("data") or {}).get("recipes") or []
    if recipes and recipes[0].get("id") is not None:
        rid = recipes[0]["id"]
        await save("proxy-my-recipe-detail.json", lambda: kitchen.proxy(f"api/v3/auth/user/recipes/{rid}", "GET"))
    else:
        say("skipped proxy-my-recipe-detail.json: no own recipes")
    await save("proxy-ingredient-search.json", lambda: kitchen.proxy(
        "api/v1/ingredients/quick-search?" + urllib.parse.urlencode({"q": "cebula", "count": 10}), "GET"))
    await save("proxy-creation-guide.json", lambda: _guide(kitchen))
    for name in written:
        say(f"wrote {out_dir / name}")
    return written
