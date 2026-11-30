"""NOVA Kitchen's public API: search, recipes, reviews and an allowlisted image proxy."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import os
import sqlite3
import subprocess
import sys
import time
from datetime import date, timedelta
from urllib.parse import urlsplit

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, ValidationError

from . import kitchenplan
from .config import Config
from .kitchen import PHOTO_EXT, Kitchen, RecipeEdit
from .kitchenhttp import KitchenError
from .net import Outbound

IMAGE_HOSTS = {"mc-web-content-cdn.tecpal.com", "mc-web-user-content-cdn.tecpal.com",
               "mc-web-content-cdn-sit.tecpal.com", "mc-recipe-web-user-prod.storage.googleapis.com"}
MAX_IMAGE = 5 * 1024 * 1024
MAX_PHOTO = 10 * 1024 * 1024
PHOTO_BODY_MAX = 14 * 1024 * 1024  # base64 of 10 MB plus JSON overhead
RECIPE_BODY_MAX = 1024 * 1024
CACHE_CAP = 300 * 1024 * 1024
MAX_AGE = 30 * 86400
CACHE_CONTROL = "private, max-age=2592000"
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}  # no SVG: it can carry script
MAX_PAGE_SIZE = 50
log = logging.getLogger(__name__)


def image_allowed(url: str) -> bool:
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return False
    low = parts.path.lower()
    if port not in (None, 443) or any(bad in low for bad in ("..", "%2e", "%2f", "\\")):
        return False
    if parts.scheme != "https" or not host or parts.username is not None or parts.password is not None:
        return False
    return host in IMAGE_HOSTS or (host == "storage.googleapis.com" and parts.path.startswith("/mc-recipe-web-"))


def _evict(folder) -> None:
    files = [f for f in folder.iterdir() if f.is_file() and not f.name.endswith(".tmp")]
    total = sum(f.stat().st_size for f in files)
    if total <= CACHE_CAP:
        return
    for f in sorted((f for f in files if f.suffix != ".type"), key=lambda f: f.stat().st_mtime):
        side = f.with_name(f.name + ".type")
        for victim in (f, side):
            if victim.exists():
                total -= victim.stat().st_size
                victim.unlink()
        if total <= CACHE_CAP:
            break


def _atomic_write(path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


BASE_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL")
LOGIN_ENV_KEYS = ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")


class FavoriteIn(BaseModel):
    translation_id: int


class PhotoIn(BaseModel):
    data_base64: str
    mime: str


class PublishIn(BaseModel):
    public: bool


class PlanIn(BaseModel):
    day: str
    slot: str
    recipe_id: int
    servings: int = 2


class ShoppingItemIn(BaseModel):
    item: str
    amount: float | None = Field(default=None, ge=0, le=100000, allow_inf_nan=False)
    unit: str = ""


class ShoppingRecipeIn(BaseModel):
    recipe_id: int
    serving_id: int | None = None
    servings: float = Field(gt=0, le=99, allow_inf_nan=False)


class CheckedIn(BaseModel):
    checked: bool


PLAN_BODY_MAX = 64 * 1024


def _today() -> date:
    return date.today()


def _systemd_env() -> str:
    try:
        return subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True,
                              timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


async def read_body(request: Request, model, limit: int, big: str):
    """Check the size before the body is read (a declared length, and the real one for chunked bodies), then parse
    it ourselves so FastAPI never buffers an oversized body into the model. Returns a model or a JSONResponse."""
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    too_big = JSONResponse({"error": big}, status_code=413)
    if declared > limit:
        return too_big
    raw = await request.body()
    if len(raw) > limit:
        return too_big
    try:
        return model.model_validate_json(raw)
    except ValidationError as exc:
        return JSONResponse({"error": "The request body is not valid.", "detail": json.loads(exc.json(include_url=False,
                            include_context=False, include_input=False))}, status_code=422)


def spawn_login(cfg: Config, read_env=_systemd_env):
    """Start `nova kitchen login` detached, with the desktop session's display variables."""
    env = {k: v for k, v in os.environ.items() if k in BASE_ENV_KEYS or k.startswith("XDG_")}
    for line in read_env().splitlines():
        key, _, value = line.partition("=")
        if key in LOGIN_ENV_KEYS and value:
            env[key] = value
    cfg.kitchen_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(cfg.kitchen_dir / "login-run.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "ab") as log:
        return subprocess.Popen([sys.executable, "-m", "nova.cli", "kitchen", "login"], env=env,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)


def router(cfg: Config, db: sqlite3.Connection, outbound: Outbound | None = None,
           kitchen: Kitchen | None = None, launch=None) -> APIRouter:
    api = APIRouter(prefix="/api/kitchen/v1")
    outbound = outbound or Outbound()
    kitchen = kitchen or Kitchen(cfg, outbound, db)
    img_dir = cfg.kitchen_dir / "img"
    launch = launch or (lambda: spawn_login(cfg))
    login_proc = None
    try:  # one-time fold of shopping lines written before the smarter merge
        kitchenplan.remerge_once(db)
    except Exception as exc:  # never stop the core over it: the pass rolled back and runs again next start
        log.warning("Kitchen shopping list merge skipped: %s", type(exc).__name__)

    def login_running() -> bool:
        return login_proc is not None and login_proc.poll() is None

    def fail(exc: KitchenError) -> JSONResponse:
        body = {"error": exc.message}
        if exc.login_needed:
            body["kitchen"] = "login_needed"
        return JSONResponse(body, status_code=exc.status)

    def off() -> JSONResponse | None:
        if not cfg.kitchen_enabled:
            return JSONResponse({"error": "Kitchen is switched off."}, status_code=404)
        return None

    @api.get("/filters")
    async def filters():
        if (r := off()) is not None:
            return r
        try:
            return await kitchen.filters()
        except KitchenError as exc:
            return fail(exc)

    @api.get("/search")
    async def search(q: str | None = None, category: list[str] = Query(default=[]),
                     ingredient_category: list[str] = Query(default=[]), complexity: str | None = None,
                     duration_max: int | None = None, rating_min: float | None = None,
                     media: str | None = None, source: str | None = None, device: str | None = None,
                     sort: str = "popularity", page: int = 1):
        if (r := off()) is not None:
            return r
        try:
            return await kitchen.search(
                page=page, q=q, category=category, ingredient_category=ingredient_category,
                complexity=complexity, duration_max=duration_max, rating_min=rating_min, media=media,
                source=source, device=device, sort=sort)
        except KitchenError as exc:
            return fail(exc)

    @api.get("/recipes/{recipe_id}")
    async def recipe(recipe_id: int):
        if (r := off()) is not None:
            return r
        try:
            return await kitchen.recipe(recipe_id)
        except KitchenError as exc:
            return fail(exc)

    @api.get("/recipes/{recipe_id}/reviews")
    async def reviews(recipe_id: int, page: int = 1, size: int = 10):
        if (r := off()) is not None:
            return r
        try:
            return await kitchen.reviews(recipe_id, page=page, size=min(max(size, 1), MAX_PAGE_SIZE))
        except KitchenError as exc:
            return fail(exc)

    @api.get("/session")
    async def session_status():
        if (r := off()) is not None:
            return r
        session = kitchen.session
        user = None
        if session.has_saved() and session.needs_check():
            try:
                user = {"name": (await kitchen.me())["name"]}
            except KitchenError as exc:
                if not exc.login_needed:
                    session.touch()  # do not ask again for 10 minutes; the state stays
        out = {**session.status(), "login_running": login_running()}
        if user:
            out["user"] = user
        return out

    @api.post("/session/login", status_code=202)
    async def session_login():
        nonlocal login_proc
        if (r := off()) is not None:
            return r
        if login_running():
            return JSONResponse({"error": "A login window is already open."}, status_code=409)
        try:
            login_proc = await asyncio.to_thread(launch)  # reads systemctl's environment
        except OSError:
            return JSONResponse({"error": "The login window could not be started."}, status_code=500)
        return {"started": True}

    @api.get("/favorites")
    async def favorites(page: int = 1, size: int = 20):
        if (r := off()) is not None:
            return r
        try:
            return await kitchen.favorites(page, min(max(size, 1), MAX_PAGE_SIZE))
        except KitchenError as exc:
            return fail(exc)

    @api.post("/favorites")
    async def favorite_add(body: FavoriteIn):
        if (r := off()) is not None:
            return r
        try:
            await kitchen.favorite_add(body.translation_id)
        except KitchenError as exc:
            return fail(exc)
        return {"translation_id": body.translation_id, "favorite": True}

    @api.delete("/favorites/{translation_id}")
    async def favorite_remove(translation_id: int):
        if (r := off()) is not None:
            return r
        try:
            await kitchen.favorite_remove(translation_id)
        except KitchenError as exc:
            return fail(exc)
        return {"translation_id": translation_id, "favorite": False}

    @api.get("/my-recipes")
    async def my_recipes(status: list[str] = Query(default=[]), page: int = 1):
        if (r := off()) is not None:
            return r
        try:
            return await kitchen.my_recipes(status or None, page)
        except KitchenError as exc:
            return fail(exc)

    @api.get("/my-recipes/{recipe_id}")
    async def my_recipe(recipe_id: int):
        if (r := off()) is not None:
            return r
        try:
            return await kitchen.my_recipe(recipe_id)
        except KitchenError as exc:
            return fail(exc)

    @api.put("/my-recipes/{recipe_id}")
    async def my_recipe_edit(recipe_id: int, request: Request):
        if (r := off()) is not None:
            return r
        body = await read_body(request, RecipeEdit, RECIPE_BODY_MAX, "That recipe is larger than 1 MB.")
        if isinstance(body, JSONResponse):
            return body
        try:
            return await kitchen.edit_recipe(recipe_id, body)
        except KitchenError as exc:
            return fail(exc)

    @api.get("/authoring/options")
    async def authoring_options():
        if (r := off()) is not None:
            return r
        try:
            return await kitchen.creation_options()
        except KitchenError as exc:
            return fail(exc)

    @api.get("/authoring/ingredients")
    async def authoring_ingredients(q: str = "", limit: int = 10):
        if (r := off()) is not None:
            return r
        try:
            return await kitchen.ingredients(q, max(1, min(limit, 20)))
        except KitchenError as exc:
            return fail(exc)

    @api.post("/my-recipes", status_code=201)
    async def my_recipe_create(request: Request):
        if (r := off()) is not None:
            return r
        body = await read_body(request, RecipeEdit, RECIPE_BODY_MAX, "That recipe is larger than 1 MB.")
        if isinstance(body, JSONResponse):
            return body
        try:
            return await kitchen.create_recipe(body)
        except KitchenError as exc:
            return fail(exc)

    @api.post("/my-recipes/{recipe_id}/photo")
    async def my_recipe_photo(recipe_id: int, request: Request):
        if (r := off()) is not None:
            return r
        body = await read_body(request, PhotoIn, PHOTO_BODY_MAX, "That file is larger than 10 MB.")
        if isinstance(body, JSONResponse):
            return body
        if body.mime not in PHOTO_EXT:
            return JSONResponse({"error": "A photo must be a JPEG, PNG or WebP image."}, status_code=400)
        if len(body.data_base64) > MAX_PHOTO * 4 // 3 + 8:
            return JSONResponse({"error": "That photo is larger than 10 MB."}, status_code=400)
        try:
            data = base64.b64decode(body.data_base64, validate=True)
        except (binascii.Error, ValueError):
            return JSONResponse({"error": "The photo is not valid base64."}, status_code=400)
        if not data:
            return JSONResponse({"error": "The photo is empty."}, status_code=400)
        if len(data) > MAX_PHOTO:
            return JSONResponse({"error": "That photo is larger than 10 MB."}, status_code=400)
        try:
            return await kitchen.upload_photo(recipe_id, data, body.mime)
        except KitchenError as exc:
            return fail(exc)

    @api.post("/my-recipes/{recipe_id}/publish")
    async def my_recipe_publish(recipe_id: int, body: PublishIn):
        if (r := off()) is not None:
            return r
        try:
            return await kitchen.publish(recipe_id, body.public)
        except KitchenError as exc:
            return fail(exc)

    @api.post("/my-recipes/{recipe_id}/delete")
    async def my_recipe_delete(recipe_id: int):
        if (r := off()) is not None:
            return r
        try:
            return await kitchen.delete(recipe_id)
        except KitchenError as exc:
            return fail(exc)

    @api.post("/my-recipes/{recipe_id}/restore")
    async def my_recipe_restore(recipe_id: int):
        if (r := off()) is not None:
            return r
        try:
            return await kitchen.restore(recipe_id)
        except KitchenError as exc:
            return fail(exc)

    @api.get("/plan")
    async def plan(start: str | None = None, days: int = 7):
        if (r := off()) is not None:
            return r
        try:
            today = _today()
            first = date.fromisoformat(start) if start else today - timedelta(days=today.weekday())
        except ValueError:
            return JSONResponse({"error": "start must be a date like 2026-11-24."}, status_code=400)
        if not 1 <= days <= 31:
            return JSONResponse({"error": "days must be between 1 and 31."}, status_code=400)
        return {"start": first.isoformat(), "days": days, "entries": kitchenplan.plan_list(db, first, days)}

    @api.post("/plan", status_code=201)
    async def plan_add(request: Request):
        if (r := off()) is not None:
            return r
        body = await read_body(request, PlanIn, PLAN_BODY_MAX, "That request is larger than 64 KB.")
        if isinstance(body, JSONResponse):
            return body
        try:
            day = date.fromisoformat(body.day)
        except ValueError:
            return JSONResponse({"error": "day must be a date like 2026-11-24."}, status_code=400)
        if body.slot not in kitchenplan.SLOTS:
            return JSONResponse({"error": "slot must be breakfast, lunch, dinner or snack."}, status_code=400)
        if not 1 <= body.servings <= 99:
            return JSONResponse({"error": "servings must be between 1 and 99."}, status_code=400)
        try:
            recipe = await kitchen.recipe(body.recipe_id)
        except KitchenError as exc:
            return fail(exc)
        return kitchenplan.plan_add(db, day, body.slot, recipe.id, recipe.name, recipe.image, body.servings)

    @api.delete("/plan")
    async def plan_clear(start: str | None = None, days: int = 7):
        if (r := off()) is not None:
            return r
        try:
            if start is None:
                raise ValueError
            first = date.fromisoformat(start)
        except ValueError:
            return JSONResponse({"error": "start is required and must be a date like 2026-11-24."}, status_code=400)
        if not 1 <= days <= 31:
            return JSONResponse({"error": "days must be between 1 and 31."}, status_code=400)
        return {"removed": kitchenplan.plan_clear(db, first, days)}

    @api.delete("/plan/{entry_id}")
    async def plan_remove(entry_id: int):
        if (r := off()) is not None:
            return r
        if not kitchenplan.plan_remove(db, entry_id):
            return JSONResponse({"error": "No such plan entry."}, status_code=404)
        return {"id": entry_id, "removed": True}

    @api.get("/shopping")
    async def shopping():
        if (r := off()) is not None:
            return r
        return {"items": kitchenplan.shopping_list(db)}

    @api.post("/shopping", status_code=201)
    async def shopping_add(request: Request):
        if (r := off()) is not None:
            return r
        body = await read_body(request, ShoppingItemIn, PLAN_BODY_MAX, "That request is larger than 64 KB.")
        if isinstance(body, JSONResponse):
            return body
        if not body.item.strip():
            return JSONResponse({"error": "item must not be empty."}, status_code=400)
        return kitchenplan.shopping_add_item(db, body.item, body.amount, body.unit)

    @api.post("/shopping/from-recipe")
    async def shopping_from_recipe(request: Request):
        if (r := off()) is not None:
            return r
        body = await read_body(request, ShoppingRecipeIn, PLAN_BODY_MAX, "That request is larger than 64 KB.")
        if isinstance(body, JSONResponse):
            return body
        try:
            recipe = await kitchen.recipe(body.recipe_id)
        except KitchenError as exc:
            return fail(exc)
        items = kitchenplan.shopping_add_recipe(db, recipe, body.serving_id, body.servings)
        if not items:
            return JSONResponse({"error": "This recipe has no ingredients NOVA can read; nothing was added."},
                                status_code=422)
        return {"items": items}

    @api.delete("/shopping")
    async def shopping_clear_all():
        if (r := off()) is not None:
            return r
        return {"removed": kitchenplan.shopping_clear_all(db)}

    @api.post("/shopping/clear-checked")
    async def shopping_clear():
        if (r := off()) is not None:
            return r
        return {"removed": kitchenplan.shopping_clear_checked(db)}

    @api.put("/shopping/{line_id}")
    async def shopping_check(line_id: int, request: Request):
        if (r := off()) is not None:
            return r
        body = await read_body(request, CheckedIn, PLAN_BODY_MAX, "That request is larger than 64 KB.")
        if isinstance(body, JSONResponse):
            return body
        line = kitchenplan.shopping_set_checked(db, line_id, body.checked)
        return line or JSONResponse({"error": "No such shopping line."}, status_code=404)

    @api.delete("/shopping/{line_id}")
    async def shopping_remove(line_id: int):
        if (r := off()) is not None:
            return r
        if not kitchenplan.shopping_remove(db, line_id):
            return JSONResponse({"error": "No such shopping line."}, status_code=404)
        return {"id": line_id, "removed": True}

    @api.get("/img")
    async def image(u: str):
        if (r := off()) is not None:
            return r
        if not image_allowed(u):
            return JSONResponse({"error": "That image host is not allowed."}, status_code=400)
        name = hashlib.sha256(u.encode()).hexdigest()
        path, side = img_dir / name, img_dir / (name + ".type")
        headers = {"Cache-Control": CACHE_CONTROL}
        if path.exists() and side.exists() and time.time() - path.stat().st_mtime <= MAX_AGE:
            try:
                if (cached := side.read_text()) in IMAGE_TYPES:  # a type cached before the allowlist is refetched
                    return Response(path.read_bytes(), media_type=cached, headers=headers)
            except OSError:
                pass  # evicted while we looked: fetch it again
        try:
            async with kitchen.pacer.slot(write=False):
                resp = await outbound.request("GET", u, reason="kitchen.public", timeout=15,
                                              follow_redirects=False)
        except KitchenError as exc:
            return fail(exc)
        except Exception:
            return JSONResponse({"error": "The image could not be fetched."}, status_code=502)
        ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
        if resp.status_code != 200 or ctype not in IMAGE_TYPES or len(resp.content) > MAX_IMAGE:
            return JSONResponse({"error": "The image could not be fetched."}, status_code=502)
        img_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write(side, ctype.encode())
        _atomic_write(path, resp.content)
        _evict(img_dir)
        return Response(resp.content, media_type=ctype, headers=headers)

    return api
