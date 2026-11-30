"""NOVA Kitchen's local weekly planner and shopping list (NOVA's own database, nothing goes to Lidl)."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
import unicodedata
from datetime import date, timedelta

from .kitchen import IngredientGroup, RecipeDetail

log = logging.getLogger(__name__)

SLOTS = ("breakfast", "lunch", "dinner", "snack")
_NUMBER = re.compile(r"^(\d+(?:\.\d+)?)$")
_FRACTION = re.compile(r"^(?:(\d+)\s+)?(\d+)/(\d+)$")


def parse_amount(text: str | None) -> float | None:
    """A plain number, a comma decimal ("0,5"), a fraction ("1/2") or a mixed one ("1 1/2"); anything else is None."""
    if text is None:
        return None
    s = str(text).strip().replace(",", ".")
    if m := _NUMBER.match(s):
        return float(m.group(1))
    if (m := _FRACTION.match(s)) and int(m.group(3)):
        return int(m.group(1) or 0) + int(m.group(2)) / int(m.group(3))
    return None


def scale(groups: list[IngredientGroup], from_amount: float,
          to_amount: float) -> list[tuple[str, float | None, str, int | None]]:
    factor = to_amount / from_amount if from_amount and from_amount > 0 and to_amount is not None else 1.0
    out = []
    for group in groups:
        for ing in group.ingredients:
            amount = parse_amount(ing.amount)
            out.append((ing.name, None if amount is None else round(amount * factor, 2), (ing.unit or "").strip(),
                        ing.ingredient_id))
    return out


# --- telling that two shopping lines are the same ingredient ---

_PAREN = re.compile(r"\([^)]*\)")
_FRACTIONS = "½¼¾⅓⅔"
_QUANTITY = re.compile(rf"^(?:\d+(?:[.,]\d+)?(?:\s*[{_FRACTIONS}])?|[{_FRACTIONS}])(?:\s*cm\b)?\s+", re.IGNORECASE)
# Name key (v2): words that only say how fresh, big or prepared an item is are dropped. They are a closed list
# of adjective forms (so "gruboziarnista" and "małże" survive); product-form words (mielony, wędzone, suszone,
# mrożony, płatki, ziarna, czerwona, dymka, ciemny, jasny) are not in it and keep different products apart.
_HARD_ADJ = ("y", "a", "e", "ego", "ej", "ą", "ych", "ym", "ymi", "emu")
_SOFT_ADJ = ("i", "ia", "ie", "iego", "iej", "ią", "ich", "im", "imi", "iemu")
_FILLER_STEMS = ("śwież", "duż", "mał", "dojrzał", "ciepł", "zimn", "naturaln", "zwyczajn", "ekologiczn", "drobn",
                 "przyrządzon", "posiekan", "pokrojon", "obran", "start", "umyt", "rozmrożon", "ugotowan")
_FILLER_WORDS = ({stem + end for stem in _FILLER_STEMS for end in _HARD_ADJ}
                 | {"średn" + end for end in _SOFT_ADJ} | {"bio", "drobno", "grubo"})
_FILLER_PHRASES = re.compile(r"\b(?:do przyprawienia|do smaku|do dekoracji|opcjonalnie)\b")
_NOT_WORD = re.compile(r"[^\w\s]")
# a leading count noun or unit word leaves the key and, for a piece count, becomes the unit
_COUNT_NOUNS = {**dict.fromkeys(("łyżka", "łyżki", "łyżek"), "łyżka"),
                **dict.fromkeys(("łyżeczka", "łyżeczki", "łyżeczek"), "łyżeczka"),
                **dict.fromkeys(("szklanka", "szklanki", "szklanek"), "szklanka"),
                **dict.fromkeys(("opakowanie", "opakowania"), "op."),
                **dict.fromkeys(("ząbek", "ząbki", "ząbków"), "ząbek"),
                **dict.fromkeys(("plaster", "plastry", "plastrów"), "plaster"),
                **dict.fromkeys(("kawałek", "kawałki", "kawałków"), "kawałek"),
                **dict.fromkeys(("garść", "garści"), "garść"),
                **dict.fromkeys(("szczypta", "szczypty", "szczypt"), "szczypta")}
# light Polish stemming: one case ending, longest first, else a fleeting "e" before k/c/w (czosnek -> czosnk)
_ENDINGS = ("ami", "ach", "ów", "om", "em", "ie", "u", "a", "y", "i", "ę", "ą", "e", "o")
_FLEETING_E = re.compile(r"([^aeiouyąęó])e([kcw])$")
_UNIT_FORMS = {**dict.fromkeys(("łyżka", "łyżki", "łyżek"), "łyżka"),
               **dict.fromkeys(("łyżeczka", "łyżeczki", "łyżeczek"), "łyżeczka"),
               **dict.fromkeys(("szczypta", "szczypty", "szczypt"), "szczypta"),
               **dict.fromkeys(("ząbek", "ząbki", "ząbków"), "ząbek"),
               **dict.fromkeys(("sztuka", "sztuki", "sztuk", "szt.", "szt"), "szt"),
               **dict.fromkeys(("garść", "garści"), "garść"),
               **dict.fromkeys(("opakowanie", "opakowania", "op."), "op.")}
_CONVERT = {"kg": ("g", 1000), "l": ("ml", 1000), "dag": ("g", 10)}


def _squash(text: str) -> str:
    return " ".join(text.split())


def _without_quantity(name: str) -> str:
    return _QUANTITY.sub("", name)


def stem_word(word: str) -> str:
    """Words of 5+ letters lose one case ending (keeping 3+ letters), or else a fleeting "e"; shorter ones stay."""
    if len(word) < 5:
        return word
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[:-len(ending)]
    # the fleeting "e" lives only in the bare form (czosnek, czosnku): an inflected stem keeps its "e" (oleju)
    return _FLEETING_E.sub(r"\1\2", word)


def _name_key(name: str) -> tuple[str, str | None]:
    """(key, count unit): the sorted stems of the words that name the product, and a leading count noun's unit."""
    raw = _squash(unicodedata.normalize("NFC", name or "").lower())
    s = _without_quantity(_squash(_PAREN.sub(" ", raw)))
    words = _NOT_WORD.sub(" ", _FILLER_PHRASES.sub(" ", s)).split()
    words = [w for w in words if w not in _FILLER_WORDS]
    count = _COUNT_NOUNS.get(words[0]) if words else None
    if count:
        words = words[1:]
    return (" ".join(sorted(stem_word(w) for w in words)) or raw), count  # "(opcjonalnie)": nothing left


def normalise_name(name: str) -> str:
    """The comparable form of an ingredient name: no quantity, brackets, fillers or count noun; stems, sorted."""
    return _name_key(name)[0]


def _counted(unit: str, count: str | None) -> str:
    return count if count and unit in ("szt", "") else unit


def normalise_unit(unit: str | None, amount: float | None) -> tuple[str, float | None]:
    """One base form per unit (łyżki -> łyżka), kg/dag -> g and l -> ml; a bare amount counts pieces."""
    u = _squash(unicodedata.normalize("NFC", unit or "").lower())
    if not u:
        return ("szt", amount) if amount is not None else ("", None)
    u = _UNIT_FORMS.get(u, u)
    if u in _CONVERT:
        base, factor = _CONVERT[u]
        return base, None if amount is None else round(amount * factor, 2)
    return u, amount


def _add_part(parts: list[dict], amount: float | None, unit: str) -> list[dict]:
    """Add an amount to the part with the same unit; unknown amounts, whatever their unit, are one "to taste" part."""
    out = [dict(p) for p in parts]
    if amount is None:
        return out if any(p["amount"] is None for p in out) else out + [{"amount": None, "unit": ""}]
    for p in out:
        if p["unit"] == unit and (p["amount"] is None) == (amount is None):
            if amount is not None:
                p["amount"] = round(p["amount"] + amount, 2)
            return out
    return out + [{"amount": amount, "unit": unit}]


# display only: storage keeps the base unit (one, few incl. fractions, many)
_PLURALS = {"łyżka": ("łyżka", "łyżki", "łyżek"), "łyżeczka": ("łyżeczka", "łyżeczki", "łyżeczek"),
            "szczypta": ("szczypta", "szczypty", "szczypt"), "ząbek": ("ząbek", "ząbki", "ząbków"),
            "garść": ("garść", "garście", "garści"), "szklanka": ("szklanka", "szklanki", "szklanek"),
            "op.": ("op.", "op.", "op.")}


def unit_label(unit: str, amount: float | None) -> str:
    """The Polish form of a base unit for an amount: 1 łyżka, 2 łyżki, 5 łyżek, 0,5 łyżki; szt shows as "szt."."""
    if unit == "szt":
        return "szt."
    forms = _PLURALS.get(unit)
    if forms is None or amount is None:
        return unit
    if amount != int(amount):
        return forms[1]
    n = int(amount)
    if n == 1:
        return forms[0]
    return forms[1] if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else forms[2]


def _number(x: float) -> str:
    return f"{round(x, 2):.2f}".rstrip("0").rstrip(".").replace(".", ",")


def format_parts(parts: list[dict]) -> str:
    """E.g. "2 łyżki + 30 g + do smaku": Polish comma decimals and plurals, no trailing zeros, unknown last."""
    texts = [f"{_number(p['amount'])} {unit_label(p['unit'], p['amount'])}".strip()
             for p in parts if p["amount"] is not None]
    if any(p["amount"] is None for p in parts):
        texts.append("do smaku")
    return " + ".join(t for t in texts if t)


def _plan_row(r) -> dict:
    return {"id": r[0], "day": r[1], "slot": r[2], "recipe_id": r[3], "name": r[4], "image": r[5], "servings": r[6]}


def plan_list(db: sqlite3.Connection, start: date, days: int = 7) -> list[dict]:
    end = start + timedelta(days=days - 1)
    rows = db.execute("SELECT id, day, slot, recipe_id, name, image, servings FROM kitchen_plan "
                      "WHERE day BETWEEN ? AND ? ORDER BY day, CASE slot WHEN 'breakfast' THEN 0 WHEN 'lunch' THEN 1 "
                      "WHEN 'dinner' THEN 2 ELSE 3 END, id", (start.isoformat(), end.isoformat())).fetchall()
    return [_plan_row(r) for r in rows]


def plan_add(db: sqlite3.Connection, day: date, slot: str, recipe_id: int, name: str, image: str | None,
             servings: int) -> dict:
    cur = db.execute("INSERT INTO kitchen_plan(day, slot, recipe_id, name, image, servings) VALUES (?,?,?,?,?,?)",
                     (day.isoformat(), slot, recipe_id, name, image, servings))
    db.commit()
    return {"id": cur.lastrowid, "day": day.isoformat(), "slot": slot, "recipe_id": recipe_id, "name": name,
            "image": image, "servings": servings}


def plan_remove(db: sqlite3.Connection, entry_id: int) -> bool:
    cur = db.execute("DELETE FROM kitchen_plan WHERE id = ?", (entry_id,))
    db.commit()
    return cur.rowcount > 0


def plan_clear(db: sqlite3.Connection, start: date, days: int = 7) -> int:
    """Remove every entry in the window [start, start + days - 1]; returns how many went."""
    end = start + timedelta(days=days - 1)
    cur = db.execute("DELETE FROM kitchen_plan WHERE day BETWEEN ? AND ?", (start.isoformat(), end.isoformat()))
    db.commit()
    return cur.rowcount


def _line(r) -> dict:
    parts = json.loads(r[6]) or [{"amount": r[2], "unit": r[3]}]  # a row from before V9 has no parts yet
    return {"id": r[0], "item": r[1], "amount": r[2], "unit": r[3], "sources": json.loads(r[4]), "checked": bool(r[5]),
            "parts": parts, "display": format_parts(parts)}


_COLS = "id, item, amount, unit, sources, checked, parts"


def shopping_list(db: sqlite3.Connection) -> list[dict]:
    return [_line(r) for r in db.execute(f"SELECT {_COLS} FROM kitchen_shopping ORDER BY checked, id")]


def _get(db: sqlite3.Connection, line_id: int) -> dict | None:
    r = db.execute(f"SELECT {_COLS} FROM kitchen_shopping WHERE id = ?", (line_id,)).fetchone()
    return _line(r) if r else None


def _write(db: sqlite3.Connection, line_id: int, parts: list[dict], sources: list[int]) -> None:
    db.execute("UPDATE kitchen_shopping SET parts = ?, amount = ?, unit = ?, sources = ? WHERE id = ?",
               (json.dumps(parts, ensure_ascii=False), parts[0]["amount"], parts[0]["unit"], json.dumps(sources),
                line_id))


def _parts_of(parts: str, amount: float | None, unit: str, count: str | None = None) -> list[dict]:
    """A line's parts in base units. A line written before V9 has none: its amount and unit stand in, and only
    then does a count noun in its name ("ząbki czosnku" 3 szt) set the unit; stored parts keep theirs."""
    stored = json.loads(parts)
    if not stored:
        u, a = normalise_unit(unit, amount)
        return _add_part([], a, _counted(u, count))
    out: list[dict] = []
    for p in stored:
        u, a = normalise_unit(p["unit"], p["amount"])
        out = _add_part(out, a, u)
    return out


def _merge_or_insert(db: sqlite3.Connection, item: str, amount: float | None, unit: str,
                     sources: list[int], ingredient_id: int | None = None) -> int:
    """Add to the oldest open line for the same ingredient, or start one.

    An ingredient with an id matches a line with that id first, then a line with the same normalised name
    (which then takes the id if it had none); one without an id matches by normalised name only."""
    item = item.strip()
    unit, amount = normalise_unit(unit, amount)
    name_key, count = _name_key(item)
    unit = _counted(unit, count)
    iid = ingredient_id if ingredient_id and ingredient_id > 0 else None
    pick = ("SELECT id, parts, sources, ingredient_id, amount, unit FROM kitchen_shopping "
            "WHERE checked = 0 AND {} = ? ORDER BY id LIMIT 1")
    row = db.execute(pick.format("ingredient_id"), (iid,)).fetchone() if iid else None
    row = row or db.execute(pick.format("name_key"), (name_key,)).fetchone()
    if row:
        _write(db, row[0], _add_part(_parts_of(row[1], row[4], row[5]), amount, unit),
               list(dict.fromkeys(json.loads(row[2]) + sources)))
        if iid and row[3] is None:
            db.execute("UPDATE kitchen_shopping SET ingredient_id = ? WHERE id = ?", (iid, row[0]))
        return row[0]
    parts = _add_part([], amount, unit)
    cur = db.execute("INSERT INTO kitchen_shopping(item, amount, unit, sources, ingredient_id, name_key, parts) "
                     "VALUES (?,?,?,?,?,?,?)",
                     (_without_quantity(item) or item, parts[0]["amount"], parts[0]["unit"],
                      json.dumps(list(dict.fromkeys(sources))),
                      iid, name_key, json.dumps(parts, ensure_ascii=False)))
    return cur.lastrowid


def shopping_add_item(db: sqlite3.Connection, item: str, amount: float | None = None, unit: str = "") -> dict:
    line_id = _merge_or_insert(db, item, amount, unit or "", [])
    db.commit()
    return _get(db, line_id)


def shopping_add_recipe(db: sqlite3.Connection, recipe: RecipeDetail, serving_id: int | None,
                        servings: float) -> list[dict]:
    chosen = next((s for s in recipe.servings if s.id == serving_id), None) if serving_id is not None else None
    chosen = chosen or next((s for s in recipe.servings if s.id == recipe.default_serving_id), None) \
        or (recipe.servings[0] if recipe.servings else None)
    if chosen is None:
        return []
    try:
        ids = [_merge_or_insert(db, name, amount, unit, [recipe.id], iid)
               for name, amount, unit, iid in scale(chosen.ingredient_groups, chosen.amount, servings) if name.strip()]
        db.commit()
    except Exception:
        db.rollback()
        raise
    return [line for i in dict.fromkeys(ids) if (line := _get(db, i))]


MERGE_MARKER = "meta:shopping-merge-v2"  # v2: the stemmed, filler-free name key


def _remerge(db: sqlite3.Connection) -> tuple[int, int]:
    rows = db.execute("SELECT id, item, amount, unit, sources, parts, ingredient_id FROM kitchen_shopping "
                      "WHERE checked = 0 ORDER BY id").fetchall()
    # lines sharing an id or a normalised name are one ingredient (also through a chain); the oldest line keeps it
    root = {r[0]: r[0] for r in rows}

    def find(x: int) -> int:
        while root[x] != x:
            root[x] = root[root[x]]
            x = root[x]
        return x

    seen: dict[tuple[str, object], int] = {}
    for line_id, item, _, _, _, _, iid in rows:
        for key in ((("id", iid),) if iid and iid > 0 else ()) + (("name", normalise_name(item)),):
            if key in seen:
                a, b = find(seen[key]), find(line_id)
                root[max(a, b)] = min(a, b)
            else:
                seen[key] = line_id
    merged: dict[int, dict] = {}
    for line_id, item, amount, unit, sources, parts, iid in rows:
        top = find(line_id)
        if top not in merged:
            merged[top] = {"item": _without_quantity(_squash(item)) or item, "parts": [], "sources": [], "iid": None}
        else:
            db.execute("DELETE FROM kitchen_shopping WHERE id = ?", (line_id,))
        t = merged[top]
        for p in _parts_of(parts, amount, unit, _name_key(item)[1]):
            t["parts"] = _add_part(t["parts"], p["amount"], p["unit"])
        t["sources"] = list(dict.fromkeys(t["sources"] + json.loads(sources)))
        t["iid"] = t["iid"] or (iid if iid and iid > 0 else None)
    for line_id, t in merged.items():
        db.execute("UPDATE kitchen_shopping SET item = ?, name_key = ?, ingredient_id = ? WHERE id = ?",
                   (t["item"], normalise_name(t["item"]), t["iid"], line_id))
        _write(db, line_id, t["parts"], t["sources"])
    # checked lines are never merged, but get their key (and parts when they have none) so they match again
    # once unchecked; parts already stored are left exactly as they are
    for line_id, item, amount, unit, parts, sources in db.execute(
            "SELECT id, item, amount, unit, parts, sources FROM kitchen_shopping WHERE checked = 1").fetchall():
        db.execute("UPDATE kitchen_shopping SET name_key = ? WHERE id = ?", (normalise_name(item), line_id))
        if not json.loads(parts):
            _write(db, line_id, _parts_of(parts, amount, unit, _name_key(item)[1]), json.loads(sources))
    return len(rows), len(merged)


def remerge_existing(db: sqlite3.Connection) -> tuple[int, int]:
    """Recompute keys and parts of every unchecked line and fold duplicates, in one transaction.

    Returns (open lines before, open lines after)."""
    try:
        counts = _remerge(db)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return counts


def remerge_once(db: sqlite3.Connection) -> tuple[int, int] | None:
    """remerge_existing the first time only; a marker row in kitchen_cache remembers that it ran."""
    if db.execute("SELECT 1 FROM kitchen_cache WHERE key = ?", (MERGE_MARKER,)).fetchone():
        return None
    try:
        before, after = _remerge(db)
        db.execute("INSERT INTO kitchen_cache(key, value, fetched_at) VALUES (?,?,?)",
                   (MERGE_MARKER, json.dumps({"before": before, "after": after}), time.time()))
        db.commit()
    except Exception:
        db.rollback()
        raise
    log.info("Kitchen shopping list merged: %d open lines became %d", before, after)
    return before, after


def shopping_set_checked(db: sqlite3.Connection, line_id: int, checked: bool) -> dict | None:
    db.execute("UPDATE kitchen_shopping SET checked = ? WHERE id = ?", (int(checked), line_id))
    db.commit()
    return _get(db, line_id)


def shopping_remove(db: sqlite3.Connection, line_id: int) -> bool:
    cur = db.execute("DELETE FROM kitchen_shopping WHERE id = ?", (line_id,))
    db.commit()
    return cur.rowcount > 0


def shopping_clear_checked(db: sqlite3.Connection) -> int:
    cur = db.execute("DELETE FROM kitchen_shopping WHERE checked = 1")
    db.commit()
    return cur.rowcount


def shopping_clear_all(db: sqlite3.Connection) -> int:
    cur = db.execute("DELETE FROM kitchen_shopping")
    db.commit()
    return cur.rowcount
