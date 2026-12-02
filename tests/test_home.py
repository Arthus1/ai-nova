import asyncio
import hashlib
import hmac
import json
import os
import stat

import httpx
import pytest

from nova import home
from nova.config import Config
from nova.net import Outbound
from nova.store import open_db


def state(entity_id, value="off", **attributes):
    return {"entity_id": entity_id, "state": value, "attributes": attributes, "last_changed": "2026-11-17T10:00:00Z"}


def reported(s, when):
    """HA's last_reported: when the entity last sent a value (Tuya meters only send on a change)."""
    return {**s, "last_reported": when}


class FakeHA:
    """Home Assistant's REST API as far as NOVA uses it."""

    def __init__(self):
        self.states = {s["entity_id"]: s for s in [
            state("light.kitchen", "on", friendly_name="Kitchen light"),
            state("light.hall", "off", friendly_name="Hall"),
            state("sensor.temp", "21.5", friendly_name="Temperature", unit_of_measurement="°C"),
            state("lock.front", "locked", friendly_name="Front door"),
            state("cover.garage", "closed", friendly_name="Garage", device_class="garage"),
            state("cover.blind", "open", friendly_name="Blind", device_class="blind"),
            state("update.core", "off", friendly_name="Core update"),
            state("switch.hidden", "off", friendly_name="Hidden", hidden=True),
            state("camera.salon", "idle", friendly_name="Salon camera"),
            state("switch.salon_privacy_mode", "on", friendly_name="Salon privacy"),
            state("switch.ikea_socket_1", "on", friendly_name="Ikea filtr Socket 1"),
            state("switch.heater_child_lock", "off", friendly_name="Child lock"),
            reported(state("sensor.ikea_power", "0.0", friendly_name="Ikea filtr Power", device_class="power",
                           unit_of_measurement="W"), "2026-11-17T11:00:00+00:00"),
            reported(state("sensor.kitchen_power", "0.0075", friendly_name="Kitchen power", device_class="power",
                           unit_of_measurement="kW"), "2026-11-17T10:00:05Z"),
            # a meter that went quiet before its socket last switched: its reading says nothing about now
            state("switch.moon_socket_1", "on", friendly_name="Moon lamp Socket 1"),
            reported(state("sensor.moon_power", "0.0", friendly_name="Moon lamp Power", device_class="power",
                           unit_of_measurement="W"), "2026-11-04T09:10:04+00:00"),
            state("sensor.heater_power", "unavailable", friendly_name="Heater power", device_class="power",
                  unit_of_measurement="W"),
        ]}
        self.areas = {"light.kitchen": "Kitchen", "sensor.temp": "Kitchen", "light.hall": "Hall"}
        # entity → HA device: a plug's switch and its power meter share one device
        self.devices = {"switch.ikea_socket_1": "d-ikea", "sensor.ikea_power": "d-ikea",
                        "light.kitchen": "d-kitchen", "sensor.kitchen_power": "d-kitchen",
                        "switch.heater_child_lock": "d-heat", "sensor.heater_power": "d-heat",
                        "light.hall": "d-hall", "switch.moon_socket_1": "d-moon", "sensor.moon_power": "d-moon"}
        self.devices_fail = False
        self.tuya = [
            {"entity_id": "camera.salon", "device_id": "d-cam", "device": "Kamera salon", "area": "Salon",
             "camera": True, "tuya_id": "tuya-cam-1"},
            {"entity_id": "switch.salon_privacy_mode", "device_id": "d-cam", "device": "Kamera salon",
             "area": "Salon", "camera": True, "tuya_id": "tuya-cam-1"},
            {"entity_id": "switch.ikea_socket_1", "device_id": "d-ikea", "device": "Ikea filtr", "area": None,
             "camera": False, "tuya_id": "tuya-ikea"},
            {"entity_id": "switch.heater_child_lock", "device_id": "d-heat", "device": "Heater", "area": None,
             "camera": False, "tuya_id": "tuya-heat"},
            {"entity_id": "sensor.ikea_power", "device_id": "d-ikea", "device": "Ikea filtr", "area": None,
             "camera": False, "tuya_id": "tuya-ikea"},
        ]
        self.forecast: list[dict] = []  # get_forecasts' daily rows, for a weather entity a test adds
        self.calls: list[tuple[str, dict]] = []
        self.token = "good-token"
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused")
        if request.headers.get("authorization") != f"Bearer {self.token}":
            return httpx.Response(401, text="401: Unauthorized")
        path = request.url.path
        if path == "/api/config":
            return httpx.Response(200, json={"version": "2026.10.4", "location_name": "Home"})
        if path == "/api/states":
            return httpx.Response(200, json=list(self.states.values()))
        if path.startswith("/api/states/"):
            found = self.states.get(path.rsplit("/", 1)[1])
            return httpx.Response(200, json=found) if found else httpx.Response(404, text="not found")
        if path == "/api/template":
            template = json.loads(request.content)["template"]
            if "integration_entities('tuya')" in template:
                return httpx.Response(200, text=json.dumps(self.tuya))
            if "device_id(s.entity_id)" in template:
                if self.devices_fail:
                    return httpx.Response(400, text="template error")
                return httpx.Response(200, text=json.dumps(self.devices))
            return httpx.Response(200, text=json.dumps(self.areas))
        if path.startswith("/api/services/"):
            _, _, _, domain, service = path.split("/")
            body = json.loads(request.content)
            self.calls.append((f"{domain}.{service}", body))
            if f"{domain}.{service}" == "weather.get_forecasts":
                if "return_response" not in request.url.params:
                    return httpx.Response(400, text="Service call requires responses but caller did not ask")
                return httpx.Response(200, json={"changed_states": [], "service_response": {
                    body["entity_id"]: {"forecast": self.forecast}}})
            if service in ("turn_on", "turn_off"):
                self.states[body["entity_id"]]["state"] = "on" if service == "turn_on" else "off"
            return httpx.Response(200, json=[])
        if path.startswith("/api/camera_proxy/"):
            return httpx.Response(200, content=b"JPEG", headers={"content-type": "image/jpeg"})
        return httpx.Response(404, text="no route")


@pytest.fixture
def ha():
    return FakeHA()


@pytest.fixture
def out(ha):
    return Outbound(httpx.MockTransport(ha))


@pytest.fixture
def hc():
    return home.HomeConfig(url="http://127.0.0.1:8123", token="good-token")


@pytest.fixture
def db(tmp_path):
    return open_db(tmp_path / "nova.db")


@pytest.fixture
def cfg(tmp_path):
    return Config(data_dir=tmp_path / "nova")


# -- policy and config -----------------------------------------------------------

def test_sensitive_devices():
    assert home.is_sensitive("lock.front")
    assert home.is_sensitive("alarm_control_panel.house")
    assert home.is_sensitive("siren.yard")
    assert home.is_sensitive("cover.garage", {"device_class": "garage"})
    assert home.is_sensitive("cover.gate", {"device_class": "gate"})
    assert not home.is_sensitive("cover.blind", {"device_class": "blind"})
    assert not home.is_sensitive("light.kitchen")


def test_config_without_token_or_url(cfg):
    cfg.home_config_file.parent.mkdir(parents=True)
    cfg.home_config_file.write_text(json.dumps({"url": "http://x:8123"}))
    assert home.read_config(cfg) is None
    cfg.home_config_file.write_text(json.dumps({"token": "t"}))
    assert home.read_config(cfg).url == home.DEFAULT_URL
    cfg.home_config_file.write_text("not json")
    assert home.read_config(cfg) is None


# -- reading -------------------------------------------------------------------

async def test_status(out, hc):
    assert await home.status(out, hc) == {"version": "2026.10.4", "location": "Home"}


async def test_a_wrong_token_and_a_dead_ha_are_named(out, hc, ha):
    with pytest.raises(home.HomeError) as wrong:
        await home.status(out, home.HomeConfig(hc.url, "bad"))
    assert wrong.value.status == 401 and "token" in str(wrong.value)
    ha.down = True
    with pytest.raises(home.HomeError) as dead:
        await home.status(out, hc)
    assert dead.value.status == 502 and "unreachable at http://127.0.0.1:8123" in str(dead.value)


async def test_entities_are_filtered_and_sorted_by_area(out, hc):
    found = await home.list_entities(out, hc)
    ids = [e["entity_id"] for e in found]
    assert "update.core" not in ids and "switch.hidden" not in ids  # unknown domain, hidden
    assert ids[:3] == ["light.hall", "light.kitchen", "sensor.temp"]  # Hall, Kitchen, Kitchen; no area last
    kitchen = next(e for e in found if e["entity_id"] == "light.kitchen")
    assert kitchen == {"entity_id": "light.kitchen", "domain": "light", "name": "Kitchen light", "state": "on",
                       "area": "Kitchen", "attributes": {"friendly_name": "Kitchen light"},
                       "last_changed": "2026-11-17T10:00:00Z", "controllable": True, "sensitive": False,
                       "power": 7.5}
    sensor = next(e for e in found if e["entity_id"] == "sensor.temp")
    assert sensor["controllable"] is False
    assert next(e for e in found if e["entity_id"] == "cover.garage")["sensitive"] is True


async def test_switches_carry_their_devices_power_reading(out, hc, ha):
    # a smart plug can be "on" while nothing behind it draws power: the page shows the watts
    found = {e["entity_id"]: e for e in await home.list_entities(out, hc)}
    assert found["switch.ikea_socket_1"]["power"] == 0.0
    assert found["light.kitchen"]["power"] == 7.5  # kW turned into W
    assert "power" not in found["light.hall"]  # no meter on that device
    assert "power" not in found["switch.heater_child_lock"]  # the meter is unavailable
    assert "power" not in found["sensor.ikea_power"]  # only switches and lights get it
    assert "power" not in found["switch.moon_socket_1"]  # the meter is older than the switch


async def test_power_is_skipped_when_devices_cannot_be_read(out, hc, ha):
    ha.devices_fail = True
    found = {e["entity_id"]: e for e in await home.list_entities(out, hc)}
    assert found["switch.ikea_socket_1"]["state"] == "on" and "power" not in found["switch.ikea_socket_1"]


def test_compact_rows_for_agents():
    row = {"entity_id": "sensor.temp", "name": "T", "area": "K", "state": "21", "controllable": False,
           "sensitive": False, "attributes": {"unit_of_measurement": "°C", "device_class": "temperature", "x": 1}}
    assert home.compact(row) == {"entity_id": "sensor.temp", "name": "T", "area": "K", "state": "21",
                                 "controllable": False, "sensitive": False, "unit": "°C",
                                 "device_class": "temperature"}


async def test_tuya_tiles(out, hc):
    devices = await home.tuya_devices(out, hc)
    # the camera's own switch and the child lock are not tiles; a one-switch device is named by its device
    # its plug meters power: the tile carries the watts (0 W here: on, but nothing behind it draws power)
    assert devices == [{"entity_id": "switch.ikea_socket_1", "domain": "switch", "name": "Ikea filtr",
                        "area": None, "state": "on", "power": 0.0}]


async def test_tuya_cameras(out, hc):
    cameras = await home.tuya_cameras(out, hc, ptz_ready=True)
    assert cameras == [{"entity_id": "camera.salon", "name": "Kamera salon", "area": "Salon", "state": "idle",
                        "privacy": True, "privacy_entity": "switch.salon_privacy_mode", "ptz": True}]
    assert (await home.tuya_cameras(out, hc, ptz_ready=False))[0]["ptz"] is False
    assert await home.tuya_camera_device(out, hc, "camera.salon") == "tuya-cam-1"
    assert await home.tuya_camera_device(out, hc, "switch.ikea_socket_1") is None


async def test_unavailable_cameras_are_left_out(out, hc, ha):
    ha.states["camera.salon"]["state"] = "unavailable"
    assert await home.tuya_cameras(out, hc, ptz_ready=True) == []


async def test_snapshot(out, hc):
    response = await home.snapshot(out, hc, "camera.salon")
    assert response.status_code == 200 and response.content == b"JPEG"
    assert not home.is_camera_id("camera.../x") and home.is_camera_id("camera.salon")


# -- acting --------------------------------------------------------------------

def last_action(db):
    return dict(db.execute("SELECT * FROM home_actions ORDER BY id DESC LIMIT 1").fetchone())


async def test_an_action_runs_and_is_logged(out, hc, ha, db):
    result = await home.perform_action(db, out, hc, {"entity_id": "light.hall", "service": "turn_on",
                                                     "data": {"brightness_pct": 40}, "actor": "ui"})
    assert result == {"state": "on"}
    assert ha.calls == [("light.turn_on", {"brightness_pct": 40, "entity_id": "light.hall"})]
    row = last_action(db)
    assert (row["actor"], row["entity_id"], row["service"], row["ok"], row["message"]) == \
        ("ui", "light.hall", "turn_on", 1, "state: on")
    assert json.loads(row["data"]) == {"brightness_pct": 40}


async def test_data_cannot_redirect_the_call(out, hc, ha, db):
    await home.perform_action(db, out, hc, {"entity_id": "light.hall", "service": "turn_on", "actor": "agent",
                                            "data": {"entity_id": "lock.front", "area_id": "x", "device_id": "y"}})
    assert ha.calls == [("light.turn_on", {"entity_id": "light.hall"})]
    assert last_action(db)["data"] is None


@pytest.mark.parametrize("request_, status, words", [
    ({"entity_id": "Light.Bad!", "service": "turn_on"}, 400, "Invalid entity_id"),
    ({"entity_id": "light.hall", "service": "turn-on"}, 400, "Invalid service"),
    ({"entity_id": "sensor.temp", "service": "turn_on"}, 403, "read-only"),
    ({"entity_id": "light.hall", "service": "reload"}, 403, "not allowed"),
    ({"entity_id": "light.ghost", "service": "turn_on"}, 404, "Unknown entity"),
    ({"entity_id": "lock.front", "service": "unlock"}, 409, "confirm"),
    ({"entity_id": "cover.garage", "service": "open_cover"}, 409, "confirm"),
])
async def test_refusals_are_logged(out, hc, ha, db, request_, status, words):
    with pytest.raises(home.HomeError) as refused:
        await home.perform_action(db, out, hc, {**request_, "actor": "agent", "run_id": "r-1"})
    assert refused.value.status == status and words in str(refused.value)
    assert ha.calls == []
    row = last_action(db)
    assert row["ok"] == 0 and row["run_id"] == "r-1" and words in row["message"]


async def test_a_sensitive_device_acts_once_confirmed(out, hc, ha, db):
    await home.perform_action(db, out, hc, {"entity_id": "lock.front", "service": "unlock", "actor": "agent",
                                            "confirm": True})
    assert ha.calls == [("lock.unlock", {"entity_id": "lock.front"})]


async def test_recent_actions_newest_first(out, hc, db):
    for service in ("turn_on", "turn_off"):
        await home.perform_action(db, out, hc, {"entity_id": "light.hall", "service": service, "actor": "ui"})
    assert [a["service"] for a in home.recent_actions(db, 10)] == ["turn_off", "turn_on"]
    assert len(home.recent_actions(db, 1)) == 1


# -- Tuya cloud (pan/tilt) -------------------------------------------------------

def test_tuya_signature_matches_tuyas_scheme():
    keys = {"access_id": "id1", "access_secret": "secret1"}
    body = json.dumps({"commands": [{"code": "ptz_stop", "value": True}]}, separators=(",", ":"))
    got = home.tuya_sign(keys, "POST", "/v1.0/iot-03/devices/d1/commands", body, "tok", "1700000000000", "n1")
    to_sign = "\n".join(["POST", hashlib.sha256(body.encode()).hexdigest(), "", "/v1.0/iot-03/devices/d1/commands"])
    want = hmac.new(b"secret1", ("id1" + "tok" + "1700000000000" + "n1" + to_sign).encode(),
                    hashlib.sha256).hexdigest().upper()
    assert got == want


async def test_tuya_commands_get_a_token_then_send():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.host, request.url.raw_path.decode(), request.headers.get("access_token")))
        if request.url.path == "/v1.0/token":
            return httpx.Response(200, json={"success": True, "result": {"access_token": "T1", "expire_time": 7200}})
        return httpx.Response(200, json={"success": True, "result": True})

    cloud = home.TuyaCloud(Outbound(httpx.MockTransport(handler)))
    keys = {"access_id": "id1", "access_secret": "s", "region": "eu"}
    await cloud.send(keys, "dev 1", [{"code": "ptz_control", "value": "2"}])
    await cloud.send(keys, "dev 1", [{"code": "ptz_stop", "value": True}])
    assert seen[0] == ("GET", "openapi.tuyaeu.com", "/v1.0/token?grant_type=1", None)
    assert seen[1] == ("POST", "openapi.tuyaeu.com", "/v1.0/iot-03/devices/dev%201/commands", "T1")
    assert len(seen) == 3  # the token is reused


async def test_tuya_errors_are_named():
    def handler(request):
        return httpx.Response(200, json={"success": False, "code": 1010, "msg": "token invalid"})
    with pytest.raises(home.HomeError, match="Tuya cloud: token invalid"):
        await home.TuyaCloud(Outbound(httpx.MockTransport(handler))).send(
            {"access_id": "i", "access_secret": "s"}, "d", [])


# -- live view (WebRTC through HA's websocket) ------------------------------------

class FakeSocket:
    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []
        self.closed = False

    async def send(self, text):
        self.sent.append(json.loads(text))

    async def recv(self):
        if not self.replies:  # a real socket waits for the next message
            await asyncio.Future()
        reply = self.replies.pop(0)
        if reply == "CLOSE":  # Home Assistant hung up
            raise ConnectionError("closed")
        return json.dumps(reply)

    async def close(self):
        self.closed = True


def connector(socket, urls):
    async def connect(url):
        urls.append(url)
        return socket
    return connect


async def test_live_view_answer_and_candidates(hc):
    socket = FakeSocket([
        {"type": "auth_required"}, {"type": "auth_ok"}, {"type": "result", "id": 1, "success": True},
        {"type": "event", "id": 1, "event": {"type": "answer", "answer": "v=0 answer"}},
        {"type": "event", "id": 1, "event": {"type": "candidate", "candidate": {"candidate": "c1", "sdpMid": "0"}}},
    ])
    urls = []
    live = home.LiveViews(connect=connector(socket, urls), settle_s=0.05)
    started = await live.start(hc, "camera.salon", "v=0 offer")
    assert urls == ["ws://127.0.0.1:8123/api/websocket"]
    assert socket.sent == [{"type": "auth", "access_token": "good-token"},
                           {"id": 1, "type": "camera/webrtc/offer", "entity_id": "camera.salon", "offer": "v=0 offer"}]
    assert started["answer"] == "v=0 answer" and started["candidates"] == [{"candidate": "c1", "sdpMid": "0"}]
    assert not socket.closed  # the stream lives as long as the socket
    await live.close(started["id"])
    assert socket.closed
    await live.close("unknown")  # harmless


@pytest.mark.parametrize("replies, status, words", [
    ([{"type": "auth_required"}, {"type": "auth_invalid"}], 401, "token"),
    ([{"type": "auth_ok"}, {"type": "result", "id": 1, "success": False, "error": {"message": "no stream"}}],
     502, "no stream"),
    ([{"type": "auth_ok"}, {"type": "event", "id": 1, "event": {"type": "error", "message": "camera offline"}}],
     502, "camera offline"),
    ([{"type": "auth_ok"}, "CLOSE"], 502, "closed the stream"),
])
async def test_live_view_failures(hc, replies, status, words):
    socket = FakeSocket(replies)
    live = home.LiveViews(connect=connector(socket, []), settle_s=0.05)
    with pytest.raises(home.HomeError) as failed:
        await live.start(hc, "camera.salon", "v=0 offer")
    assert failed.value.status == status and words in str(failed.value)
    assert socket.closed
