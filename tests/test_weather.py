"""The weather from Home Assistant: what `weather.read` takes from HA, and what NOVA says (`weather.say`).
FakeHA stands in for HA; nothing real is called."""

from datetime import date

import httpx
import pytest

from nova import home, weather
from nova.net import Outbound
from test_home import FakeHA, state

TODAY = date(2026, 12, 2)


def row(day, condition, high, low, rain=0.0, **more):
    return {"datetime": f"2026-12-{day:02d}T11:00:00+00:00", "condition": condition, "temperature": high,
            "templow": low, "precipitation": rain, "wind_speed": 9.4, **more}


@pytest.fixture
def ha():
    ha = FakeHA()
    ha.states["weather.forecast_home"] = state(
        "weather.forecast_home", "sunny", friendly_name="Forecast Home", temperature=-3.8, humidity=57,
        wind_speed=6.8, temperature_unit="°C", wind_speed_unit="km/h", precipitation_unit="mm",
        attribution="Weather forecast from met.no")
    ha.forecast = [row(2, "sunny", -0.3, -4.6), row(3, "cloudy", 2.3, -5.0),
                   row(4, "rainy", 4.0, 1.0, rain=3.5), row(5, "snowy", 0.0, -2.0)]
    return ha


@pytest.fixture
def out(ha):
    return Outbound(httpx.MockTransport(ha))


HC = home.HomeConfig(url="http://127.0.0.1:8123", token="good-token")


async def test_now_and_three_days_from_the_weather_entity(out, ha):
    found = await weather.read(out, HC, TODAY)
    assert found["now"] == {"condition": "sunny", "words": "sunny", "temperature": -3.8, "humidity": 57.0, "wind": 6.8}
    assert [(d["date"], d["words"], d["high"], d["low"]) for d in found["days"]] == [
        ("2026-12-02", "sunny", -0.3, -4.6), ("2026-12-03", "cloudy", 2.3, -5.0), ("2026-12-04", "rain", 4.0, 1.0)]
    assert found["units"] == {"temperature": "°C", "wind": "km/h", "precipitation": "mm"}
    # one read-only call, asked with a response; nothing else is called on HA
    assert ha.calls == [("weather.get_forecasts", {"entity_id": "weather.forecast_home", "type": "daily"})]


async def test_days_already_past_are_skipped(out, ha):
    found = await weather.read(out, HC, date(2026, 12, 3))
    assert [d["date"] for d in found["days"]] == ["2026-12-03", "2026-12-04", "2026-12-05"]


async def test_no_weather_entity_is_none(out, ha):
    del ha.states["weather.forecast_home"]
    assert await weather.read(out, HC, TODAY) is None
    assert ha.calls == []
    assert "no weather entity" in weather.say(None)


async def test_a_dead_ha_is_an_error(out, ha):
    ha.down = True
    with pytest.raises(home.HomeError):
        await weather.read(out, HC, TODAY)


async def test_what_nova_says(out, ha):
    found = await weather.read(out, HC, TODAY)
    assert weather.say(found, "what's the weather") == (
        "Now: sunny, minus 4 degrees. Today: sunny, up to 0 degrees, down to minus 5 degrees, no rain. "
        "Tomorrow: cloudy, up to 2 degrees, down to minus 5 degrees, no rain.")
    assert weather.say(found, "will it rain tomorrow") == (
        "Tomorrow: cloudy, up to 2 degrees, down to minus 5 degrees, no rain.")
    assert weather.say(found, "the weather the day after tomorrow") == (
        "The day after tomorrow: rain, up to 4 degrees, down to 1 degree, 3.5 mm of rain or snow.")
    assert weather.say(found, "what's the weather today").startswith("Now: sunny") and "Tomorrow" not in \
        weather.say(found, "what's the weather today")
    ha.forecast = ha.forecast[:1]
    assert weather.say(await weather.read(out, HC, TODAY), "tomorrow?") == "There is no forecast for tomorrow yet."


async def test_a_day_missing_from_the_forecast_is_never_another_days(out, ha):
    ha.forecast = ha.forecast[1:]  # HA has no row for today any more
    found = await weather.read(out, HC, TODAY)
    assert weather.say(found, "weather tomorrow").startswith("Tomorrow: cloudy")
    assert weather.say(found, "what's the weather today") == "Now: sunny, minus 4 degrees."
    assert "Today" not in weather.say(found, "what's the weather")


def test_a_rainy_day_with_no_amount_does_not_say_no_rain():
    day = {"condition": "rainy", "words": "rain", "high": 5.0, "low": 2.0, "precipitation": 0.0, "chance": None}
    assert weather._forecast(day, {"temperature": "°C", "precipitation": "mm"}) == "rain, up to 5 degrees, down to 2 degrees"


def test_a_chance_of_rain_is_said_when_ha_gives_one():
    day = {"words": "rain", "high": 5.0, "low": 2.0, "precipitation": 1.0, "chance": 70.0}
    assert weather._forecast(day, {"temperature": "°C", "precipitation": "mm"}) == (
        "rain, up to 5 degrees, down to 2 degrees, 70 percent chance of rain")
