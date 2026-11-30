"""NOVA Kitchen public client: Monsieur Cuisine recipe search/detail/reviews with NOVA's own DTOs.

Portions ported from Unofficial-Monsieur-Cuisine-MCP, Copyright pgreda, Apache-2.0
(recipes/search.py `_build_search_params`, recipes/client.py `_call_proxy_api`, recipes/favorites.py,
recipes/lifecycle.py, recipes/payloads.py, recipes/authoring.py, recipes/ingredients.py, recipes/media.py;
devices and nutrients live in kitchendevices.py).
"""
import asyncio
import hashlib
import logging
import re
import sqlite3
import uuid
from html.parser import HTMLParser
from urllib.parse import quote, urlencode, urlsplit

from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from nova.config import Config
from nova.kitchenauth import Session
from nova.kitchendevices import (
    MC_SMART_DEVICE_ID, PROGRAMS, _default_step_title, build_nutrients, build_steps, merge_nutrients)
from nova.kitchenhttp import TTL, KitchenCache, KitchenError, Pacer, _api_error_message, json_or_error
from nova.net import Outbound

log = logging.getLogger(__name__)

API = "https://mc-api.tecpal.com"
LOGIN_MESSAGE = re.compile(r"unauthori|not logged|login|session|token|expired", re.I)
BASE_URL = "https://www.monsieur-cuisine.com"
PROXY_URL = BASE_URL + "/proxy-api"
AJAX_URL = BASE_URL + "/wp-admin/admin-ajax.php"
CREATE_RECIPE_PATH = "create-recipe"
WRITE_TIMEOUT = 45
MEDIA_READY = "3"
MEDIA_POLLS, MEDIA_POLL_DELAY = 5, 2.0
VALID_SOURCES = {"official", "member"}  # pgreda: filters[source]
PHOTO_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
BROWSER_USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


class RecipeCard(BaseModel):
    id: int
    translation_id: int | None = None
    name: str
    image: str | None = None
    duration_min: int | None = None
    prep_min: int | None = None
    complexity: str | None = None
    complexity_level: int | None = None
    rating: float | None = None
    rating_count: int = 0
    device_types: list[str] = []
    categories: list[str] = []
    url: str | None = None
    status: str | None = None
    source: str | None = None  # "official" (Monsieur Cuisine) or "member" (community)
    markdown: str = ""


class SearchPage(BaseModel):
    total: int
    page: int
    total_pages: int
    recipes: list[RecipeCard]


class Ingredient(BaseModel):
    name: str
    amount: str | None = None
    unit: str | None = None
    ingredient_id: int | None = None
    description: str | None = None
    optional: bool = False


class IngredientGroup(BaseModel):
    name: str | None = None
    ingredients: list[Ingredient]


class RampLevelRead(BaseModel):
    speed: float | None = None
    time_s: int | None = None


class DeviceSetting(BaseModel):
    mode: str | None = None
    temperature: float | None = None
    speed: float | None = None
    time_s: int | None = None
    weight: float | None = None
    reverse: bool = False
    turbo: bool = False
    egg_size: str | None = None
    egg_texture: str | None = None
    cleaning_duration: str | None = None
    ramp: list[RampLevelRead] | None = None


class Step(BaseModel):
    order: int
    title: str | None = None
    text: str
    device: DeviceSetting | None = None


class Serving(BaseModel):
    id: int
    amount: float
    unit: str
    ingredient_groups: list[IngredientGroup]
    steps: list[Step]


class Nutrient(BaseModel):
    name: str
    unit: str
    amount: float


class RecipeDetail(RecipeCard):
    description: str = ""
    tips: str = ""
    default_serving_id: int | None = None
    servings: list[Serving] = []
    nutrients: list[Nutrient] = []
    own: bool = False
    category_ids: list[int] = []  # own recipes only: the ids behind `categories`, for the editor


class EditIngredient(BaseModel):
    name: str
    amount: str | float | int | None = None
    unit: str | None = None
    ingredient_id: int | None = None
    optional: bool = False


class EditGroup(BaseModel):
    name: str | None = None
    ingredients: list[EditIngredient]


class EditNutrients(BaseModel):
    calories: int | None = None
    protein: int | None = None
    carbohydrate: int | None = None
    fat: int | None = None


class RampLevel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    speed: int | float
    time_seconds: int


class EditStep(BaseModel):
    """One step: text plus an optional device program, as devices.py `_build_step_mode` takes it."""
    model_config = ConfigDict(extra="forbid")
    title: str | None = None
    text: str = ""
    program: str | None = None
    temperature_celsius: int | float | None = None
    speed: int | float | None = None
    time_seconds: int | None = None
    weight_grams: int | float | None = None
    reverse: bool | None = None
    egg_size: Literal["small", "medium", "large"] | None = None
    egg_texture: str | None = None
    cleaning_duration: str | None = None
    ramp_steps: list[RampLevel] | None = None
    # the index of one of the recipe's current steps to carry over as it is (program and settings included);
    # only title and text may come with it
    keep: int | None = None

    @model_validator(mode="after")
    def _keep_stands_alone(self):
        if self.keep is not None:
            extra = sorted(self.model_fields_set - {"keep", "title", "text"})
            if extra:
                raise ValueError(f"A kept step cannot also set {extra}; leave `keep` out to rebuild the step.")
        return self


class RecipeEdit(BaseModel):
    """The fields of one of my recipes that can change; None means keep as it is."""
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    description: str | None = None
    tips: str | None = None
    complexity: int | None = None  # a complexity id (see the authoring options), not the name
    category_ids: list[int] | None = None
    duration_min: int | None = None
    prep_min: int | None = None
    servings: float | None = None
    serving_unit: str | None = None
    ingredient_groups: list[EditGroup] | None = None
    steps: list[EditStep] | None = None  # when given, every step is rebuilt
    nutrients: EditNutrients | None = None


class Review(BaseModel):
    id: int
    rating: int
    text: str
    author: str
    date: str


class ReviewPage(BaseModel):
    total: int
    page: int
    total_pages: int
    reviews: list[Review]


def image_path(url: str | None) -> str | None:
    return "/api/kitchen/v1/img?u=" + quote(url, safe="") if url else None


def card_markdown(card: RecipeCard) -> str:
    link = f"/#kitchen/recipe/{card.id}"
    name = card.name.replace("[", "\\[").replace("]", "\\]")
    parts = [f"**[{name}]({link})**"]
    if card.duration_min is not None:
        parts.append(f"{card.duration_min} min")
    if card.complexity:
        parts.append(card.complexity)
    if card.rating is not None:
        parts.append(f"★ {card.rating:.1f}")
    line = " · ".join(parts)
    return f"[![{name}]({card.image})]({link})\n{line}" if card.image else line


_BLOCK = {"p", "br", "div", "li", "ul", "ol", "tr", "table", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)  # entities are decoded once, here
        self.parts: list[str] = []
        self._skip = 0

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in _BLOCK:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK:
            self.parts.append(" ")


def _plain(html: str | None) -> str:
    if not html:
        return ""
    p = _Text()
    p.feed(html)
    p.close()
    return " ".join("".join(p.parts).replace("\xa0", " ").split())


def _card(raw: dict) -> RecipeCard:
    thumb = raw.get("thumbnail") or {}
    card = RecipeCard(
        id=raw["id"], translation_id=raw.get("translationId"), name=raw.get("name") or "",
        image=image_path(thumb.get("landscape") or thumb.get("portrait")),
        duration_min=raw.get("duration"), prep_min=raw.get("preparationDuration"),
        complexity=raw.get("complexity"), complexity_level=raw.get("complexityLevel"),
        rating=raw.get("rating"), rating_count=raw.get("totalRating") or 0,
        device_types=list(raw.get("deviceTypes") or []),
        categories=[c["name"] for c in raw.get("categories") or [] if c.get("name")],
        url=raw.get("url"), status=raw.get("status"), source=raw.get("source"))
    card.markdown = card_markdown(card)
    return card


def _data(body, what: str) -> dict:
    data = body.get("data") if isinstance(body, dict) else None
    if data is None or data == "":
        return {}
    if not isinstance(data, dict):
        raise KitchenError(502, f"Monsieur Cuisine answered in an unexpected shape ({what}).")
    return data


def _cards(items, make, what: str, unwrap=False) -> list[RecipeCard]:
    """Cards from an upstream list. A malformed or deleted item is skipped (counted, never logged with values);
    a list that is not a list at all is a 502, never a bare 500."""
    if not isinstance(items, list):
        raise KitchenError(502, f"Monsieur Cuisine answered in an unexpected shape ({what}).")
    cards, skipped = [], 0
    for item in items:
        try:
            raw = (item.get("recipe") or item) if unwrap else item
            if not isinstance(raw, dict) or raw.get("isDeleted") or raw.get("id") is None:
                raise KeyError("id")
            cards.append(make(raw))
        except (KeyError, TypeError, AttributeError, ValidationError):
            skipped += 1
    if skipped and not cards:
        log.warning("kitchen %s: every one of %d items was malformed and skipped", what, len(items))
    elif skipped:
        log.debug("kitchen %s: skipped %d of %d malformed items", what, skipped, len(items))
    return cards


def _device(raw: dict | None) -> DeviceSetting | None:
    if not raw:
        return None
    s = (raw.get("settings") or [{}])[0]
    speed = s.get("speedFloat") if s.get("speedFloat") is not None else s.get("speed")
    return DeviceSetting(mode=raw.get("mode"), temperature=s.get("temperature"), speed=speed,
                         time_s=s.get("time"), weight=s.get("weight"),
                         reverse=bool(raw.get("reverse")), turbo=bool(raw.get("turbo")))


def _ingredient(raw: dict) -> Ingredient:
    sid = raw.get("systemIngredientId")
    name = (raw.get("name") or "").strip() or (raw.get("description") or "").strip()
    if not name and (category := ((raw.get("ingredientCategory") or {}).get("name") or "").strip()):
        name = f"{category} (#{sid})" if sid and sid > 0 else category
    return Ingredient(name=name, amount=raw.get("amount") or None,
                      unit=raw.get("unit") or None, ingredient_id=sid if sid and sid > 0 else None,
                      description=raw.get("description") or None)


def _serving(raw: dict) -> Serving:
    groups = {g["id"]: g for g in raw.get("ingredientGroups") or [] if "id" in g}
    buckets: dict[int | None, list[Ingredient]] = {}
    for ing in sorted(raw.get("ingredients") or [], key=lambda i: i.get("order", 0)):
        gid = ing.get("ingredientGroupId")
        buckets.setdefault(gid if gid in groups else None, []).append(_ingredient(ing))
    # Assumption: ungrouped ingredients (null or unknown group id) come first, under a nameless group.
    ordered = ([None] if None in buckets else []) + [
        g["id"] for g in sorted(groups.values(), key=lambda g: g.get("order", 0)) if g["id"] in buckets]
    steps = [Step(order=s.get("order", 0), title=s.get("name") or None, text=s.get("description") or "",
                  device=_device(s.get("deviceSetting")))
             for s in sorted(raw.get("steps") or [], key=lambda s: s.get("order", 0))]
    return Serving(id=raw["id"], amount=raw.get("amount") or 0, unit=raw.get("servingUnit") or "",
                   ingredient_groups=[IngredientGroup(name=groups[g].get("name") if g is not None else None, ingredients=buckets[g]) for g in ordered],
                   steps=steps)


def _nutrient_amount(n: dict) -> float:
    for k in ("amountFloat", "amount"):
        if n.get(k) is not None:
            return n[k]
    return 0


def _detail(raw: dict) -> RecipeDetail:
    card = _card(raw)
    return RecipeDetail(
        **card.model_dump(), description=raw.get("description") or "", tips=_plain(raw.get("hintsAndTips")),
        default_serving_id=raw.get("defaultServingSizeId"),
        servings=[_serving(s) for s in raw.get("servingSizes") or []],
        nutrients=[Nutrient(name=n["name"], unit=n.get("unit") or "", amount=_nutrient_amount(n))
                   for n in raw.get("nutrients") or []])


def _review(raw: dict) -> Review:
    return Review(id=raw["id"], rating=raw.get("rating") or 0, text=raw.get("message") or "",
                  author=(raw.get("author") or {}).get("name") or "", date=raw.get("updatedAt") or "")


# --- my recipes (v3 own-recipe shape) -------------------------------------------------------------
MY_STATUSES = ["draft", "pending", "private-publish", "publish", "rejected"]
_MY_VALID = {*MY_STATUSES, "approved", "trash"}
# Unverified write field: confirm in the smoke test on a throwaway draft.
TIPS_FIELD = "hintsAndTips"


def _own_media_url(raw: dict) -> str | None:
    for key in ("thumbnail", "detailsImage"):
        url = ((raw.get(key) or {}).get("landscapeMedia") or {}).get("url")
        if url:
            return url
    return None


def _own_card(raw: dict) -> RecipeCard:
    """Port of pgreda `_summarize_my_recipe`, into NOVA's card."""
    complexity = raw.get("complexity")
    card = RecipeCard(
        id=raw["id"], name=raw.get("title") or "", image=image_path(_own_media_url(raw)),
        duration_min=raw.get("readyInTime"), prep_min=raw.get("preparationTime"),
        complexity=complexity.get("name") if isinstance(complexity, dict) else complexity,
        rating=raw.get("rating"),
        categories=[c["name"] for c in raw.get("categories") or [] if isinstance(c, dict) and c.get("name")],
        status=raw.get("status"))
    card.markdown = card_markdown(card)
    return card


def _own_device(mode: dict | None) -> DeviceSetting | None:
    """The write-shape `mode` of an own recipe's step (devices.py `_build_step_mode`) as a DeviceSetting."""
    if not mode:
        return None
    levels = mode.get("deviceSettings") or [{}]
    st = levels[0]
    setting = mode.get("modeSetting") or {}
    ramp = ([RampLevelRead(speed=lv.get("speed"), time_s=lv.get("time")) for lv in levels]
            if mode.get("type") == "ramp" else None)
    return DeviceSetting(mode=mode.get("type"), temperature=st.get("temperature"), speed=st.get("speed"),
                         time_s=st.get("time"), weight=st.get("weight"), reverse=st.get("clockwise") is False,
                         egg_size=setting.get("size"), egg_texture=setting.get("texture"),
                         cleaning_duration=setting.get("duration"), ramp=ramp)


def _own_serving(raw: dict) -> Serving:
    groups = []
    for g in sorted(raw.get("ingredientGroups") or [], key=lambda g: g.get("order", 0)):
        ings = [Ingredient(name=i.get("name") or "", amount=str(i["amount"]) if i.get("amount") not in (None, "") else None,
                           unit=i.get("unit") or None, optional=bool(i.get("isOptional")),
                           ingredient_id=i["systemIngredientId"] if (i.get("systemIngredientId") or 0) > 0 else None)
                for i in sorted(g.get("ingredients") or [], key=lambda i: i.get("order", 0))]
        groups.append(IngredientGroup(name=g.get("name") or None, ingredients=ings))
    steps = [Step(order=n, title=st.get("title") or None, text=st.get("description") or "",
                  device=_own_device(st.get("mode")))
             for n, st in enumerate(raw.get("steps") or [])]
    return Serving(id=raw.get("id") or 0, amount=raw.get("amount") or 0, unit=raw.get("unit") or "",
                   ingredient_groups=groups, steps=steps)


def _own_detail(raw: dict) -> RecipeDetail:
    card = _own_card(raw)
    servings = [_own_serving(s) for s in raw.get("servingSizes") or []]
    first = (raw.get("servingSizes") or [{}])[0]
    card.prep_min = first.get("preparationTime", card.prep_min)
    card.duration_min = first.get("readyInTime", card.duration_min)
    card.markdown = card_markdown(card)
    return RecipeDetail(
        **card.model_dump(), description=raw.get("description") or "", tips=_plain(raw.get("hintsAndTips")),
        default_serving_id=servings[0].id if servings else None, servings=servings,
        nutrients=[Nutrient(name=n.get("name") or "", unit=n.get("unit") or "", amount=n.get("amount") or 0)
                   for n in raw.get("nutrients") or []],
        category_ids=[c["id"] for c in raw.get("categories") or [] if isinstance(c, dict) and c.get("id")],
        own=True)


def _serving_to_put_payload(serving: dict) -> dict:
    """Map a serving size from the GET shape back to the PUT shape (pgreda `_serving_to_put_payload`)."""
    steps = []
    for st in serving.get("steps") or []:
        api_step = {"title": st.get("title", ""), "description": st.get("description", "")}
        if st.get("mode"):  # the stored mode is already in the write shape
            api_step["mode"] = st["mode"]
        steps.append(api_step)
    groups = []
    for group in serving.get("ingredientGroups") or []:
        ingredients = []
        for ing in group.get("ingredients") or []:
            item = {"name": ing.get("name", ""), "amount": "" if ing.get("amount") is None else str(ing["amount"]),
                    "unit": ing.get("unit", ""), "order": ing.get("order", 0)}
            system_id = ing.get("systemIngredientId")
            if system_id and system_id >= 1:
                item["systemIngredientId"] = system_id
            if ing.get("isOptional"):
                item["isOptional"] = True
            ingredients.append(item)
        groups.append({"name": group.get("name", ""), "isDefault": group.get("isDefault", False),
                       "order": group.get("order", 0), "ingredients": ingredients})
    return {"isDefault": serving.get("isDefault", True), "amount": serving.get("amount", 0),
            "unit": serving.get("unit", ""), "instruction": serving.get("instruction", ""),
            "preparationTime": serving.get("preparationTime", 1), "readyInTime": serving.get("readyInTime", 1),
            "steps": steps, "ingredientGroups": groups}


def _recipe_to_put_payload(recipe: dict) -> dict:
    """Rebuild the full update (PUT) payload from a fetched own recipe (pgreda `_recipe_to_put_payload`)."""
    payload: dict = {
        "status": recipe.get("status", "draft"), "source": recipe.get("source", "member"),
        "languageLocale": recipe.get("languageLocale"),
        "deviceTypeIds": [d["id"] for d in (recipe.get("deviceTypes") or []) if d.get("id")],
        "title": recipe.get("title", ""), "allowSocialSharing": recipe.get("allowSocialSharing", False),
        "nutrients": [{"name": n.get("name"), "amount": n.get("amount"), "unit": n.get("unit", "")}
                      for n in (recipe.get("nutrients") or [])],
    }
    if recipe.get("description") is not None:
        payload["description"] = recipe["description"]
    if recipe.get("hintsAndTips"):  # the PUT is a full replace: carry the tips or an edit wipes them
        payload[TIPS_FIELD] = recipe["hintsAndTips"]
    complexity = recipe.get("complexity")
    if isinstance(complexity, dict) and complexity.get("id"):
        payload["complexityId"] = complexity["id"]
    category_ids = [c["id"] for c in (recipe.get("categories") or []) if c.get("id")]
    if category_ids:
        payload["categoryIds"] = category_ids
    for key in ("thumbnail", "detailsImage"):
        media = recipe.get(key)
        if isinstance(media, dict):
            landscape, portrait = media.get("landscapeMedia") or {}, media.get("portraitMedia") or {}
            if landscape.get("id") or portrait.get("id"):
                payload[key] = {"portraitMediaId": portrait.get("id"), "landscapeMediaId": landscape.get("id"),
                                "portraitIsAiGenerated": bool(portrait.get("isAiGenerated")),
                                "landscapeIsAiGenerated": bool(landscape.get("isAiGenerated"))}
    servings = [_serving_to_put_payload(s) for s in (recipe.get("servingSizes") or [])]
    if servings:
        payload["servingSizes"] = servings
    return payload


def _empty_serving() -> dict:
    return {"isDefault": True, "amount": 0, "unit": "", "instruction": "", "preparationTime": 1,
            "readyInTime": 1, "steps": [], "ingredientGroups": []}


# pgreda ingredients.py `_GENERAL_INGREDIENTS_BY_LANGUAGE`: a group needs a name to be publishable.
_GENERAL_INGREDIENTS = {
    "pl": "Składniki ogólne", "en": "General Ingredients", "de": "Allgemeine Zutaten",
    "fr": "Ingrédients courants", "it": "Ingredienti generali", "nl": "Algemene ingrediënten",
    "cs": "Obecné suroviny",
}


def _default_ingredient_group_name(language: str) -> str:
    return _GENERAL_INGREDIENTS.get(language.split("-")[0].lower(), "General Ingredients")


def _edit_groups(groups: list[EditGroup], language: str) -> list[dict]:
    """pgreda `_build_ingredient_groups` / `_build_ingredient`: the first group is the default one."""
    out = []
    for gi, g in enumerate(groups):
        ings = []
        for order, ing in enumerate(g.ingredients):
            if not ing.name:
                raise KitchenError(400, "Each ingredient needs a name.")
            item = {"name": ing.name, "amount": "" if ing.amount is None else str(ing.amount),
                    "unit": ing.unit or "", "order": order}
            if ing.optional:
                item["isOptional"] = True
            if ing.ingredient_id is not None:
                if ing.ingredient_id < 1:
                    raise KitchenError(400, "An ingredient id must be positive; leave it out for free text.")
                item["systemIngredientId"] = ing.ingredient_id
            ings.append(item)
        out.append({"name": g.name or _default_ingredient_group_name(language), "isDefault": gi == 0, "order": gi, "ingredients": ings})
    return out


def _steps(steps: list[EditStep], language: str, current: list[dict] | None = None) -> list[dict]:
    """The new steps in the edit's order: a `keep` step is the current one (PUT shape) with only title/text replaced."""
    current = current or []
    out = []
    for position, st in enumerate(steps, start=1):
        if st.keep is not None:
            if not 0 <= st.keep < len(current):
                raise KitchenError(400, f"There is no step {st.keep} to keep; the recipe has {len(current)} steps.")
            step = dict(current[st.keep])
            if st.title is not None:
                step["title"] = st.title
            if "text" in st.model_fields_set:
                step["description"] = st.text
            out.append(step)
            continue
        given = st.model_dump(exclude_none=True)
        given["title"] = given.get("title") or _default_step_title(language, position)
        try:
            out += build_steps([given], language)
        except ValueError as e:
            raise KitchenError(400, str(e)) from None
    return out


def _apply_edit(raw: dict, ch: RecipeEdit, language: str) -> dict:
    """pgreda `edit_recipe`: change only what is given, on the default (first) serving."""
    payload = _recipe_to_put_payload(raw)
    if ch.name is not None:
        payload["title"] = ch.name
    if ch.description is not None:
        payload["description"] = ch.description
    if ch.tips is not None:
        payload[TIPS_FIELD] = ch.tips
    if ch.complexity is not None:
        payload["complexityId"] = ch.complexity
    if ch.category_ids is not None:
        payload["categoryIds"] = ch.category_ids
    if ch.nutrients is not None:
        payload["nutrients"] = merge_nutrients(payload.get("nutrients"), **ch.nutrients.model_dump())
    if any(v is not None for v in (ch.servings, ch.serving_unit, ch.prep_min, ch.duration_min,
                                   ch.steps, ch.ingredient_groups)):
        servings = payload.get("servingSizes") or [_empty_serving()]
        sv = servings[0]
        if ch.servings is not None:
            sv["amount"] = ch.servings
        if ch.serving_unit is not None:
            sv["unit"] = ch.serving_unit
        if ch.prep_min is not None:
            sv["preparationTime"] = ch.prep_min
        if ch.duration_min is not None:
            sv["readyInTime"] = ch.duration_min
        if ch.steps is not None:
            sv["steps"] = _steps(ch.steps, language, sv.get("steps"))
        if ch.ingredient_groups is not None:
            sv["ingredientGroups"] = _edit_groups(ch.ingredient_groups, language)
        payload["servingSizes"] = servings
    return payload


class Kitchen:
    def __init__(self, cfg: Config, outbound: Outbound, db: sqlite3.Connection, pacer: Pacer | None = None,
                 session: Session | None = None, sleep=asyncio.sleep):
        self._sleep = sleep  # between media polls; tests pass a stub
        self.cfg, self.outbound, self.pacer = cfg, outbound, pacer or Pacer()
        self.session = session or Session(cfg)
        self.cache = KitchenCache(db)

    def _public_headers(self) -> dict:
        """What the website sends. Without `device-type: web` Tecpal returns official recipes with every
        ingredient name null."""
        lang = self.cfg.kitchen_language
        return {"Accept-Language": lang, "device-type": "web", "x-request-id": str(uuid.uuid4()),
                "User-Agent": BROWSER_USER_AGENT, "Origin": BASE_URL,
                "Referer": f"{BASE_URL}/{lang.split('-')[0].lower()}/"}

    async def _get(self, path: str, context: str, params=None, headers: dict | None = None) -> dict:
        async with self.pacer.slot(write=False):
            try:
                r = await self.outbound.request(
                    "GET", API + path, reason="kitchen.public", timeout=15, params=params,
                    headers={**self._public_headers(), **(headers or {})})
            except (httpx.TimeoutException, httpx.TransportError):
                raise KitchenError(502, f"Monsieur Cuisine did not answer ({context}).") from None
        return json_or_error(r, context)

    async def filters(self) -> dict:
        key = f"filters:{self.cfg.kitchen_language}"
        if (hit := self.cache.get(key, TTL["filters"])) is not None:
            return hit
        data = (await self._get("/api/v1/recipes/filters", "filters")).get("data") or {}
        out = data.get("filters", [])
        self.cache.put(key, out)
        return out

    def search_params(self, q: str | None = None, category: list[str] = (), ingredient_category: list[str] = (),
                      complexity: str | None = None, duration_max: int | None = None,
                      rating_min: float | None = None, media: str | None = None, source: str | None = None,
                      calories_max: int | None = None, device: str | None = None,
                      sort: str = "popularity") -> list[tuple[str, str]]:
        p: list[tuple[str, str]] = []
        if q:
            p.append(("q", q))
        p.append(("filters[deviceType]", device or self.cfg.kitchen_device))
        p += [("filters[category][]", c) for c in category]
        p += [("filters[ingredientCategory][]", c) for c in ingredient_category]
        if complexity:
            p.append(("filters[complexity]", complexity))
        if duration_max is not None:
            p.append(("filters[duration][to]", str(duration_max)))
        if rating_min is not None:
            p.append(("filters[rating][from]", str(rating_min)))
        if media:
            p.append(("filters[media]", media))
        if source:
            if source not in VALID_SOURCES:
                raise KitchenError(400, f"source must be one of {sorted(VALID_SOURCES)}.")
            p.append(("filters[source]", source))
        if calories_max is not None:
            p.append(("filters[nutrientsCalories][to]", str(calories_max)))
        p += [("sortBy[0][field]", sort), ("sortBy[0][direction]", "DESC")]
        return p

    async def search(self, page: int = 1, **filters) -> SearchPage:
        params = self.search_params(**filters)
        digest = hashlib.sha1(repr(params).encode()).hexdigest()
        key = f"search:v3:{self.cfg.kitchen_language}:{digest}:{page}"
        if (hit := self.cache.get(key, TTL["search"])) is not None:
            return SearchPage(**hit)
        data = (await self._get(f"/api/v1/recipes/search/page/{page}", "search", params=params)).get("data") or {}
        out = SearchPage(total=data.get("total") or 0, page=data.get("currentPage") or page,
                         total_pages=data.get("totalPage") or 0,
                         recipes=[_card(r) for r in data.get("recipes") or []])
        self.cache.put(key, out.model_dump())
        return out

    async def recipe(self, recipe_id: int) -> RecipeDetail:
        key = f"recipe:v2:{self.cfg.kitchen_language}:{recipe_id}"
        if (hit := self.cache.get(key, TTL["recipe"])) is not None:
            return RecipeDetail(**hit)
        try:
            body = await self._get(f"/api/v2/recipes/{recipe_id}", "recipe")
        except KitchenError as e:
            if e.status == 404:
                raise KitchenError(404, "No such recipe.") from None
            if e.status == 409:
                if self.session.has_saved():  # an unpublished recipe may be one of mine
                    try:
                        return await self.my_recipe(recipe_id)
                    except KitchenError as own:
                        if own.login_needed or own.status != 404:
                            raise
                raise KitchenError(409, "This recipe is not published.") from None
            raise
        raw = (body.get("data") or {}).get("recipe")
        if not raw:
            raise KitchenError(404, "No such recipe.")
        out = _detail(raw)
        self.cache.put(key, out.model_dump())
        return out

    async def reviews(self, recipe_id: int, page: int = 1, size: int = 10) -> ReviewPage:
        key = f"reviews:{self.cfg.kitchen_language}:{recipe_id}:{page}:{size}"
        if (hit := self.cache.get(key, TTL["reviews"])) is not None:
            return ReviewPage(**hit)
        body = await self._get(f"/api/v1/recipe-reviews/recipes/{recipe_id}/reviews", "reviews",
                               params={"page": page, "size": size})
        data = body.get("data") or {}
        out = ReviewPage(total=data.get("total") or 0, page=data.get("currentPage") or page,
                         total_pages=data.get("totalPage") or 0,
                         reviews=[_review(r) for r in data.get("reviews") or []])
        self.cache.put(key, out.model_dump())
        return out

    def _account_headers(self, cookies: dict[str, str], referer_path: str = "") -> dict:
        """The headers of a same-origin fetch from the web app (Akamai rejects calls without them).
        The Cookie header is built per request; cookies are never stored on the shared client."""
        lang = self.cfg.kitchen_language
        return {
            "Accept": "application/json, text/plain, */*", "Accept-Language": lang,
            "Content-Type": "application/json", "device-type": "web", "x-request-id": str(uuid.uuid4()),
            "User-Agent": BROWSER_USER_AGENT, "Origin": BASE_URL,
            "Referer": f"{BASE_URL}/{lang.split('-')[0].lower()}/{referer_path}",
            "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items()),
        }

    async def proxy(self, endpoint: str, method: str, payload: dict | None = None, *,
                    write: bool = False, timeout: float = 15, referer_path: str = "") -> dict:
        cookies = self.session.cookies()  # raises login_needed when there is no saved session
        body: dict = {"endpoint": endpoint, "lang": self.cfg.kitchen_language, "method": method}
        if payload is not None:
            body["payload"] = payload
        context = f"{method} {endpoint.split('?')[0]}"
        async with self.pacer.slot(write=write):
            r = await self.account_request("POST", PROXY_URL, context=context, write=write, timeout=timeout,
                                           json=body, headers=self._account_headers(cookies, referer_path))
        try:
            if r.status_code == 401 or (r.status_code == 403 and (
                    (msg := _api_error_message(r)) is None or LOGIN_MESSAGE.search(msg))):
                raise KitchenError(403, "The Lidl session expired; log in again.", login_needed=True)
            if r.status_code == 403:  # a plain business error from the API, not a lost login
                raise KitchenError(502, f"{context} failed (403): {_api_error_message(r)}")
            data = json_or_error(r, context)
        except KitchenError as e:
            if e.login_needed:
                self.session.mark("expired")
            raise
        if data.get("code") not in (None, 0):
            raise KitchenError(502, f"Monsieur Cuisine refused the request: {data.get('message') or data['code']}")
        self.session.mark("logged_in")
        return data

    async def account_request(self, method: str, url: str, *, context: str, write: bool = False, **kw):
        """An account call; whatever cookies the response sets are dropped from the shared client. A timeout or
        a lost connection is a 502; for a write it may still have happened upstream, so the message says so."""
        try:
            return await self.outbound.request(method, url, reason="kitchen.account", **kw)
        except (httpx.TimeoutException, httpx.TransportError):
            msg = f"Monsieur Cuisine did not answer ({context})."
            raise KitchenError(502, msg + (" It may have succeeded; check before retrying." if write else "")) from None
        finally:
            self.outbound.forget_cookies()

    async def me(self) -> dict:
        data = (await self.proxy("api/v1/users", "GET")).get("data") or {}
        user = data.get("user") or data
        return {"id": user.get("id"), "name": user.get("name") or user.get("displayName") or ""}

    async def favorites(self, page: int = 1, size: int = 20) -> SearchPage:
        data = _data(await self.proxy(
            f"api/v2/bookmarks/recipe/details/page/{page}/size/{size}"
            "?sortBy[0][field]=date&sortBy[0][direction]=DESC", "GET"), "favorites")
        items = data.get("bookmarks") if "bookmarks" in data else data.get("recipes", [])
        recipes = _cards(items, _card, "favorites", unwrap=True)
        return SearchPage(total=data.get("total") or 0, page=data.get("currentPage") or page,
                          total_pages=data.get("totalPage") or 0, recipes=recipes)

    async def favorite_add(self, translation_id: int) -> None:
        await self.proxy("api/v2/bookmarks/recipe", "POST",
                         {"bookmarkItem": [{"translationId": translation_id}]}, write=True)

    async def favorite_remove(self, translation_id: int) -> None:
        await self.proxy("api/v2/bookmarks/recipe", "PUT", {"bookmarkItem": [
            {"translationId": translation_id, "isActive": False, "forceDelete": True}]}, write=True)

    # --- my recipes -------------------------------------------------------------------------------
    async def my_recipes(self, statuses: list[str] | None = None, page: int = 1, size: int = 20) -> SearchPage:
        statuses = list(MY_STATUSES) if not statuses else list(statuses)
        if bad := [x for x in statuses if x not in _MY_VALID]:
            raise KitchenError(400, f"Unknown recipe status {bad}; use any of {sorted(_MY_VALID)}.")
        query = f"size={size}&page={page}&sortBy[0][field]=title&sortBy[0][direction]=ASC"
        query += "".join(f"&filters[status][]={x}" for x in statuses)
        data = _data(await self.proxy(f"api/v3/auth/user/recipes?{query}", "GET"), "my recipes")
        return SearchPage(total=data.get("total") or 0, page=data.get("currentPage") or page,
                          total_pages=data.get("totalPage") or 0,
                          recipes=_cards(data.get("recipes") or [], _own_card, "my recipes"))

    async def my_recipe_raw(self, recipe_id: int) -> dict:
        """A missing or foreign id comes back as HTTP 200 with an empty body, so check for it."""
        data = await self.proxy(f"api/v3/auth/user/recipes/{recipe_id}", "GET")
        raw = (data.get("data") or {}).get("recipe")
        if not raw:
            raise KitchenError(404, "No such recipe among your recipes.")
        return raw

    async def my_recipe(self, recipe_id: int) -> RecipeDetail:
        return _own_detail(await self.my_recipe_raw(recipe_id))

    def _forget(self, recipe_id: int) -> None:
        self.cache.drop(f"recipe:v2:{self.cfg.kitchen_language}:{recipe_id}")

    async def edit_recipe(self, recipe_id: int, changes: RecipeEdit) -> RecipeDetail:
        if not changes.model_fields_set:
            raise KitchenError(400, "Nothing to change.")
        payload = _apply_edit(await self.my_recipe_raw(recipe_id), changes, self.cfg.kitchen_language)
        try:
            await self.proxy(f"api/v3/auth/user/recipes/{recipe_id}", "PUT", payload, write=True, timeout=30)
        except KitchenError as e:
            if "not complete" in e.message:
                raise KitchenError(409, f"That edit would leave the recipe incomplete ({_incomplete(e)}); "
                                        "adjust it and retry.") from None
            raise
        finally:
            self._forget(recipe_id)
        return await self.my_recipe(recipe_id)

    # --- authoring --------------------------------------------------------------------------------
    async def creation_options(self) -> dict:
        """pgreda `get_recipe_creation_options`: the WordPress guide, which only answers with the create page as Referer."""
        lang = self.cfg.kitchen_language
        key = f"options:{lang}"
        if (hit := self.cache.get(key, TTL["options"])) is None:
            cookies = self.session.cookies()
            headers = self._account_headers(cookies, CREATE_RECIPE_PATH)
            headers.pop("Content-Type")  # a form post, not JSON
            async with self.pacer.slot(write=False):
                r = await self.account_request("POST", AJAX_URL, context="recipe options", timeout=15,
                                               data={"action": "load_recipe_post"}, headers=headers)
            try:
                guide = json_or_error(r, "recipe options").get("guide")
            except KitchenError as e:
                if e.login_needed:
                    self.session.mark("expired")
                raise
            if not isinstance(guide, dict):  # WordPress answers a lost login with "0" or an empty guide
                self.session.mark("expired")
                raise KitchenError(403, "The Lidl session expired; log in again.", login_needed=True)
            hit = {
                "complexity_levels": [{"id": x["id"], "name": x["name"], "level": int(x.get("term_order") or 0)}
                                      for x in guide.get("level_options") or []],
                "categories": [{"id": x["id"], "name": x["name"]} for x in guide.get("category_options") or []],
                "serving_units": [x["unit_name"] for x in guide.get("serving_units") or []],
                "ingredient_units": [{"name": x["unit_name"], "short_name": x.get("unit_short_name")}
                                     for x in guide.get("ingredient_units") or []],
                "device_types": [{"id": x["id"], "name": x["name"], "slug": x["slug"]}
                                 for x in guide.get("device_options") or []],
            }
            self.cache.put(key, hit)
        return {**hit, "programs": PROGRAMS}

    async def ingredients(self, q: str, limit: int = 10) -> list[dict]:
        if not q.strip():
            return []
        data = (await self.proxy("api/v1/ingredients/quick-search?" + urlencode({"q": q, "count": limit}),
                                 "GET")).get("data") or {}
        return [{"id": i.get("systemIngredientId", i.get("id")), "name": i.get("name") or "",
                 "unit": i.get("unit") or i.get("unitName")} for i in data.get("ingredients") or []]

    async def create_recipe(self, edit: RecipeEdit) -> RecipeDetail:
        """pgreda `create_recipe`: a draft with the basics, then one PUT with the serving (a PUT is a full replace)."""
        lang = self.cfg.kitchen_language
        if not edit.name:
            raise KitchenError(400, "A recipe needs a name.")
        base: dict = {"status": "draft", "source": "member", "languageLocale": lang,
                      "deviceTypeIds": [MC_SMART_DEVICE_ID], "title": edit.name, "allowSocialSharing": False,
                      "nutrients": build_nutrients(**edit.nutrients.model_dump()) if edit.nutrients else []}
        if edit.description:
            base["description"] = edit.description
        if edit.tips:
            base[TIPS_FIELD] = edit.tips
        if edit.complexity is not None:
            base["complexityId"] = edit.complexity
        if edit.category_ids:
            base["categoryIds"] = edit.category_ids
        serving = None
        if any(v is not None for v in (edit.servings, edit.serving_unit, edit.prep_min, edit.duration_min,
                                       edit.steps, edit.ingredient_groups)):
            # built (and so validated) before the draft exists: a bad step leaves nothing behind
            serving = {"isDefault": True, "amount": edit.servings if edit.servings is not None else 0,
                       "unit": edit.serving_unit or "", "instruction": "",
                       "preparationTime": edit.prep_min if edit.prep_min is not None else 1,
                       "readyInTime": edit.duration_min if edit.duration_min is not None else 1,
                       "steps": _steps(edit.steps or [], lang),
                       "ingredientGroups": _edit_groups(edit.ingredient_groups or [], lang)}
        may_have = ("The create call did not finish cleanly. It may have succeeded anyway: "
                    "check your recipes before retrying.")
        try:  # never retried: the server can create the recipe and still answer with a gateway error
            created = await self.proxy("api/v3/auth/user/recipes/", "POST", base, write=True,
                                       timeout=WRITE_TIMEOUT, referer_path=CREATE_RECIPE_PATH)
        except KitchenError as e:
            if e.status >= 500:
                raise KitchenError(502, may_have) from None
            raise
        recipe_id = ((created.get("data") or {}).get("recipe") or {}).get("id")
        if not recipe_id:
            raise KitchenError(502, "Monsieur Cuisine did not say which recipe it created; check your recipes.")
        if serving is not None:
            try:
                await self.proxy(f"api/v3/auth/user/recipes/{recipe_id}", "PUT", {**base, "servingSizes": [serving]},
                                 write=True, timeout=WRITE_TIMEOUT, referer_path=CREATE_RECIPE_PATH)
            except KitchenError as e:
                raise KitchenError(e.status, f"The draft was created (recipe {recipe_id}) but saving its details "
                                             f"failed: {e.message}", e.login_needed) from None
        return await self.my_recipe(recipe_id)

    async def upload_photo(self, recipe_id: int, data: bytes, mime: str) -> dict:
        """pgreda `media.py`: presigned URL, PUT the bytes, wait for processing, attach to the recipe."""
        raw = await self.my_recipe_raw(recipe_id)  # a foreign id fails before anything is uploaded
        presign = (await self.proxy("api/v1/media/image/upload-url", "POST", {
            "fileName": f"{uuid.uuid4()}.{PHOTO_EXT[mime]}", "mimeType": mime}, write=True, timeout=WRITE_TIMEOUT,
            referer_path=CREATE_RECIPE_PATH)).get("data") or {}
        url, media_id = presign.get("url"), presign.get("mediaId")
        if not url or media_id is None or urlsplit(url).scheme != "https":
            raise KitchenError(502, "The media service did not return an upload URL; try again later.")
        async with self.pacer.slot(write=True):  # straight to storage: no cookies, only what the URL was signed for
            r = await self.account_request("PUT", url, context="photo upload", write=True, timeout=WRITE_TIMEOUT,
                                          content=data,
                                          headers={**(presign.get("extraHeaders") or {}), "Content-Type": mime})
        if r.status_code >= 400:
            raise KitchenError(502, f"Uploading the photo failed ({r.status_code}).")
        for attempt in range(MEDIA_POLLS):
            media = ((await self.proxy(f"api/v1/media?ids[]={media_id}", "GET")).get("data") or {}).get("media") or []
            if media and media[0].get("uploadStatus") == MEDIA_READY:
                break
            if attempt < MEDIA_POLLS - 1:
                await self._sleep(MEDIA_POLL_DELAY)
        else:
            raise KitchenError(504, "The photo is still being processed; try attaching it again in a minute.")
        ref = {"portraitMediaId": None, "landscapeMediaId": media_id,
               "portraitIsAiGenerated": False, "landscapeIsAiGenerated": False}
        payload = _recipe_to_put_payload(raw)
        payload["thumbnail"], payload["detailsImage"] = dict(ref), dict(ref)
        try:
            await self.proxy(f"api/v3/auth/user/recipes/{recipe_id}", "PUT", payload, write=True, timeout=WRITE_TIMEOUT,
                             referer_path=CREATE_RECIPE_PATH)
        finally:
            self._forget(recipe_id)
        return {"media_id": media_id, "recipe": (await self.my_recipe(recipe_id)).model_dump()}

    async def _patch_status(self, recipe_id: int, status: str) -> None:
        try:
            await self.proxy(f"api/v3/auth/user/recipes/{recipe_id}", "PATCH", {"status": status},
                             write=True, timeout=30)
        except KitchenError as e:
            if "not complete" in e.message:
                raise KitchenError(409, f"Cannot publish: {_incomplete(e)}. Complete the recipe first: it needs a "
                                        "cover photo, complexity, categories, a serving size, at least one "
                                        "ingredient and a title on every step and ingredient group.") from None
            raise
        finally:
            self._forget(recipe_id)

    async def _set_status(self, recipe_id: int, status: str) -> dict:
        raw = await self.my_recipe_raw(recipe_id)
        await self._patch_status(recipe_id, status)
        return {"recipe_id": recipe_id, "title": raw.get("title"), "previous_status": raw.get("status"),
                "status": status}

    async def publish(self, recipe_id: int, public: bool) -> dict:
        out = await self._set_status(recipe_id, "pending" if public else "private-publish")
        return {**out, "published": True, "visibility": "public" if public else "private", "in_review": public}

    async def delete(self, recipe_id: int) -> dict:
        raw = await self.my_recipe_raw(recipe_id)
        if raw.get("status") == "pending":  # the backend allows only pending -> private-publish -> trash
            await self._patch_status(recipe_id, "private-publish")
        await self._patch_status(recipe_id, "trash")
        return {"recipe_id": recipe_id, "title": raw.get("title"), "previous_status": raw.get("status"),
                "status": "trash", "deleted": True}

    async def restore(self, recipe_id: int) -> dict:
        return await self._set_status(recipe_id, "draft")


def _incomplete(e: KitchenError) -> str:
    m = re.search(r"not complete[^\"}]*", e.message)
    return m.group(0).strip() if m else "the recipe is not complete"
