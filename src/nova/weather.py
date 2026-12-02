"""The weather, from Home Assistant: its weather entity's conditions now and its daily forecast (today and the
next two days). Read only: nothing is called on HA but `weather.get_forecasts`, which changes nothing."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from . import home
from .net import Outbound

DAYS = 3  # today and the next two
# HA's weather conditions, in words (https://developers.home-assistant.io/docs/core/entity/weather)
CONDITIONS = {
    "clear-night": "clear", "cloudy": "cloudy", "exceptional": "exceptional weather", "fog": "foggy", "hail": "hail",
    "lightning": "thunderstorms", "lightning-rainy": "thunderstorms with rain", "partlycloudy": "partly cloudy",
    "pouring": "pouring rain", "rainy": "rain", "snowy": "snow", "snowy-rainy": "sleet", "sunny": "sunny",
    "windy": "windy", "windy-variant": "windy and cloudy",
}


WET = {"rainy", "pouring", "snowy", "hail", "lightning"}  # conditions that already say rain or snow


def _words(condition: object) -> str:
    return CONDITIONS.get(str(condition), str(condition or "unknown").replace("-", " "))


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _day(stamp: object) -> date | None:
    try:
        return datetime.fromisoformat(str(stamp)).astimezone().date()
    except ValueError:
        return None


async def read(out: Outbound, hc: home.HomeConfig, today: date) -> dict | None:
    """Now and the forecast for `today` and the next two days; None when HA has no weather entity."""
    found = sorted((s for s in await home._ha(out, hc, "GET", "/api/states") or []
                    if str(s.get("entity_id", "")).startswith("weather.")), key=lambda s: s["entity_id"])
    if not found:
        return None
    entity = found[0]
    a = entity.get("attributes") or {}
    answer = await home._ha(out, hc, "POST", "/api/services/weather/get_forecasts?return_response",
                            {"entity_id": entity["entity_id"], "type": "daily"})
    rows = (((answer or {}).get("service_response") or {}).get(entity["entity_id"]) or {}).get("forecast") or []
    by_day = {}
    for row in rows:
        when = _day(row.get("datetime"))
        if when and when not in by_day:
            by_day[when] = row
    days = []
    for n in range(DAYS):
        when = today + timedelta(days=n)
        row = by_day.get(when)
        if row is None:
            continue
        days.append({"date": when.isoformat(), "offset": n, "condition": row.get("condition"), "words": _words(row.get("condition")),
                     "high": _number(row.get("temperature")), "low": _number(row.get("templow")),
                     "precipitation": _number(row.get("precipitation")),
                     "chance": _number(row.get("precipitation_probability")), "wind": _number(row.get("wind_speed"))})
    return {
        "entity_id": entity["entity_id"], "name": a.get("friendly_name") or entity["entity_id"],
        "now": {"condition": entity.get("state"), "words": _words(entity.get("state")),
                "temperature": _number(a.get("temperature")), "humidity": _number(a.get("humidity")),
                "wind": _number(a.get("wind_speed"))},
        "units": {"temperature": a.get("temperature_unit") or "°C", "wind": a.get("wind_speed_unit") or "km/h",
                  "precipitation": a.get("precipitation_unit") or "mm"},
        "days": days, "source": a.get("attribution") or "",
    }


# -- read out ---------------------------------------------------------------------------

def _degrees(value: float | None, unit: str) -> str:
    if value is None:
        return "unknown"
    n = round(value)
    return f"{'minus ' if n < 0 else ''}{abs(n)} degree{'' if abs(n) == 1 else 's'}" if unit == "°C" else f"{n}{unit}"


def _forecast(day: dict, units: dict) -> str:
    said = day["words"]
    if day["high"] is not None:
        said += f", up to {_degrees(day['high'], units['temperature'])}"
    if day["low"] is not None:
        said += f", down to {_degrees(day['low'], units['temperature'])}"
    rain = day["precipitation"]
    if day["chance"] is not None and day["chance"] >= 30:
        said += f", {round(day['chance'])} percent chance of rain"
    elif rain:
        said += f", {rain:g} {units['precipitation']} of rain or snow"
    elif rain == 0 and not WET & set(str(day.get("condition", "")).split("-")):  # "rain, …, no rain" says nothing
        said += ", no rain"
    return said


def _which(sentence: str) -> int | None:
    """The day the sentence asks about: 0 today, 1 tomorrow, 2 the day after; None for no day."""
    words = sentence.lower()
    if "day after tomorrow" in words or "pojutrze" in words:
        return 2
    if "tomorrow" in words or "jutro" in words:
        return 1
    if "today" in words or "tonight" in words or "dzis" in words or "dziś" in words:
        return 0
    return None


def say(found: dict | None, sentence: str = "") -> str:
    """The answer to a weather question, built by code from `read`'s data (never by a model)."""
    if found is None:
        return "Home Assistant has no weather entity, so I cannot tell the weather. Add the Met.no integration there."
    units, days, now = found["units"], {d["offset"]: d for d in found["days"]}, found["now"]  # a missing day stays missing
    names = ("Today", "Tomorrow", "The day after tomorrow")
    asked = _which(sentence)
    if asked:  # tomorrow or the day after: that day only
        day = days.get(asked)
        return f"{names[asked]}: {_forecast(day, units)}." if day else f"There is no forecast for {names[asked].lower()} yet."
    parts = []
    if now["temperature"] is not None:
        parts.append(f"Now: {now['words']}, {_degrees(now['temperature'], units['temperature'])}.")
    if 0 in days:
        parts.append(f"Today: {_forecast(days[0], units)}.")
    if asked is None and 1 in days:
        parts.append(f"Tomorrow: {_forecast(days[1], units)}.")
    return " ".join(parts) or "There is no forecast yet."
