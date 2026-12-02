import json

import httpx
import pytest
from fastapi.testclient import TestClient

from nova import home
from nova.api import create_app
from nova.net import Outbound
from nova.store import open_db

from test_api import ApiShelf
from test_chat import FakeBrain
from test_home import FakeHA

BASE = "http://127.0.0.1:4700"
PAGE = {"Origin": BASE}
TOKEN = {"X-Nova-Token": "t0ken"}


class FakeLive:
    def __init__(self):
        self.started, self.closed = [], []

    async def start(self, hc, entity_id, offer):
        self.started.append((hc.url, entity_id, offer))
        return {"id": "s1", "answer": "v=0 answer", "candidates": []}

    async def close(self, session):
        self.closed.append(session)


@pytest.fixture
def setup(cfg, tmp_path):
    ha = FakeHA()
    tuya = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host.startswith("openapi.tuya"):
            tuya.append(request.url.path)
            if request.url.path == "/v1.0/token":
                return httpx.Response(200, json={"success": True, "result": {"access_token": "T", "expire_time": 7200}})
            return httpx.Response(200, json={"success": True, "result": True})
        return ha(request)

    cfg.token_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.token_path.write_text("t0ken")
    home.write_config(cfg, home.HomeConfig("http://ha.local:8123", "good-token"))
    cfg.tuya_config_file.write_text(json.dumps({"access_id": "i", "access_secret": "s", "region": "eu"}))
    live = FakeLive()
    app = create_app(cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound(httpx.MockTransport(handler)),
                     home_live=live)
    with TestClient(app, base_url=BASE) as client:
        yield {"client": client, "cfg": cfg, "ha": ha, "tuya": tuya, "live": live,
               "db": open_db(cfg.db_path)}


# -- reads ---------------------------------------------------------------------

def test_status_never_shows_the_token(setup):
    found = setup["client"].get("/api/home/status").json()
    assert found == {"configured": True, "connected": True, "url": "http://ha.local:8123",
                     "version": "2026.10.4", "location": "Home"}
    assert "token" not in json.dumps(found)


def test_status_when_ha_is_down_or_not_set(setup):
    setup["ha"].down = True
    found = setup["client"].get("/api/home/status").json()
    assert found["connected"] is False and "unreachable" in found["error"] and found["status"] == 502
    home.write_config(setup["cfg"], None)
    assert setup["client"].get("/api/home/status").json() == {
        "configured": False, "connected": False, "url": home.DEFAULT_URL}
    assert setup["client"].get("/api/home/entities").status_code == 412
    assert setup["client"].get("/api/home/tuya").status_code == 412
    assert setup["client"].get("/api/home/weather").status_code == 412


def test_weather_for_the_overview(setup):
    from datetime import date

    from test_home import state
    from test_weather import row
    client, ha = setup["client"], setup["ha"]
    assert client.get("/api/home/weather").json() == {"weather": None}  # HA without a weather entity
    ha.states["weather.home"] = state("weather.home", "sunny", temperature=-3.8, temperature_unit="°C")
    today = date.today()
    ha.forecast = [{**row(1, "sunny", 1.0, -4.0), "datetime": f"{today.isoformat()}T12:00:00"}]
    found = client.get("/api/home/weather").json()["weather"]
    assert found["now"]["temperature"] == -3.8 and [d["date"] for d in found["days"]] == [today.isoformat()]
    ha.down = True
    assert client.get("/api/home/weather").status_code == 502


def test_entities_with_filters(setup):
    client = setup["client"]
    kitchen = client.get("/api/home/entities", params={"area": "KITCHEN", "compact": "1"}).json()["entities"]
    assert [e["entity_id"] for e in kitchen] == ["light.kitchen", "sensor.temp"]
    assert kitchen[1] == {"entity_id": "sensor.temp", "name": "Temperature", "area": "Kitchen", "state": "21.5",
                          "controllable": False, "sensitive": False, "unit": "°C"}
    lights = client.get("/api/home/entities", params={"domain": "light"}).json()["entities"]
    assert {e["entity_id"] for e in lights} == {"light.kitchen", "light.hall"} and "attributes" in lights[0]
    one = client.get("/api/home/entities", params={"entity_id": "lock.front", "compact": "1"}).json()["entities"]
    assert one[0]["sensitive"] is True


def test_tiles_and_cameras(setup):
    found = setup["client"].get("/api/home/tuya").json()
    assert [d["name"] for d in found["devices"]] == ["Ikea filtr"]
    assert found["cameras"][0]["ptz"] is True and found["cameras"][0]["privacy"] is True


def test_snapshot(setup):
    client = setup["client"]
    picture = client.get("/api/home/camera/snapshot", params={"entity_id": "camera.salon"})
    assert picture.status_code == 200 and picture.content == b"JPEG"
    assert picture.headers["content-type"] == "image/jpeg" and picture.headers["cache-control"] == "no-store"
    assert client.get("/api/home/camera/snapshot", params={"entity_id": "light.hall"}).status_code == 400


def test_the_log_starts_empty(setup):
    assert setup["client"].get("/api/home/actions").json()["actions"] == []


# -- writes ---------------------------------------------------


# -- writes (more) ------------------------------------------------------

def test_after_the_switch_nova_acts_and_logs(setup):
    client = setup["client"]
    done = client.post("/api/home/action", headers=TOKEN,
                       json={"entity_id": "light.hall", "service": "turn_on", "run_id": "r-9"})
    assert done.json() == {"ok": True, "state": "on"}
    [row] = client.get("/api/home/actions").json()["actions"]
    assert (row["actor"], row["run_id"], row["ok"]) == ("agent", "r-9", 1)
    client.post("/api/home/action", headers=PAGE, json={"entity_id": "light.hall", "service": "turn_off", "actor": "ui"})
    assert client.get("/api/home/actions", params={"limit": "1"}).json()["actions"][0]["actor"] == "ui"


def test_after_the_switch_a_refusal_keeps_its_status(setup):
    refused = setup["client"].post("/api/home/action", headers=TOKEN,
                                   json={"entity_id": "lock.front", "service": "unlock"})
    assert refused.status_code == 409 and refused.json()["ok"] is False and "confirm" in refused.json()["error"]


def test_after_the_switch_a_caller_needs_the_token(setup):
    client = setup["client"]
    assert client.post("/api/home/action", json={"entity_id": "light.hall", "service": "turn_on"}).status_code == 401
    assert client.post("/api/home/action", headers={"X-Nova-Token": "wrong"},
                       json={"entity_id": "light.hall", "service": "turn_on"}).status_code == 401
    assert setup["ha"].calls == []


def test_after_the_switch_connect_is_verified_first(setup):
    client = setup["client"]
    bad = client.post("/api/home/config", headers=PAGE, json={"url": "http://127.0.0.1:8123", "token": "bad"})
    assert bad.status_code == 400 and "401" in bad.json()["error"]
    assert home.read_config(setup["cfg"]).token == "good-token"
    assert client.post("/api/home/config", headers=PAGE, json={"url": "ftp://x"}).status_code == 400
    ok = client.post("/api/home/config", headers=PAGE, json={"url": "http://127.0.0.1:8123/", "token": "good-token"})
    assert ok.json()["ok"] is True and home.read_config(setup["cfg"]).url == "http://127.0.0.1:8123"
    client.request("DELETE", "/api/home/config", headers=PAGE)
    assert home.read_config(setup["cfg"]) is None


def test_after_the_switch_pan_tilt_goes_to_tuya(setup):
    client = setup["client"]
    moved = client.post("/api/home/camera/ptz", headers=PAGE, json={"entity_id": "camera.salon", "direction": "up"})
    assert moved.json() == {"ok": True}
    assert setup["tuya"] == ["/v1.0/token", "/v1.0/iot-03/devices/tuya-cam-1/commands",
                             "/v1.0/iot-03/devices/tuya-cam-1/commands"]  # move, then stop
    assert client.post("/api/home/camera/ptz", headers=PAGE,
                       json={"entity_id": "camera.salon", "direction": "spin"}).status_code == 400
    assert client.post("/api/home/camera/ptz", headers=PAGE,
                       json={"entity_id": "camera.nope", "direction": "up"}).status_code == 404


# -- live view --------------------------------------------------------------------

def test_live_view(setup):
    client = setup["client"]
    started = client.post("/api/home/camera/webrtc", headers=PAGE,
                          json={"entity_id": "camera.salon", "offer": "v=0 offer"})
    assert started.json()["answer"] == "v=0 answer"
    assert setup["live"].started == [("http://ha.local:8123", "camera.salon", "v=0 offer")]
    client.request("DELETE", "/api/home/camera/webrtc", params={"id": "s1"})
    assert setup["live"].closed == ["s1"]
    assert client.post("/api/home/camera/webrtc", headers=PAGE,
                       json={"entity_id": "camera.salon", "offer": "nonsense"}).status_code == 400
    assert client.post("/api/home/camera/webrtc", json={"entity_id": "camera.salon",
                                                        "offer": "v=0"}).status_code == 401
