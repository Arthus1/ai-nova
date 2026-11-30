"""Home Assistant gateway: NOVA holds the HA token, decides what may be controlled, and logs every attempt
in `home_actions`. The token and the Tuya keys never leave the core."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx

from .config import Config
from .net import Outbound

DEFAULT_URL = "http://127.0.0.1:8123"  # HA runs with host networking on this machine

# Domains anyone (page or agent) may act on through the gateway.
CONTROLLABLE_DOMAINS = frozenset({
    "light", "switch", "fan", "climate", "cover", "media_player", "scene", "script",
    "vacuum", "input_boolean", "input_number", "input_select", "humidifier", "button",
    "water_heater", "lock", "alarm_control_panel", "valve", "lawn_mower", "siren",
})
# Domains that are only read (shown, never called).
READ_ONLY_DOMAINS = frozenset({
    "sensor", "binary_sensor", "weather", "person", "device_tracker", "sun", "calendar", "camera",
})
# Services never allowed through the gateway, even on controllable domains.
BLOCKED_SERVICES = frozenset({"reload", "remove", "delete", "set_code", "clear_code"})
# Domains a Tuya tile can switch on/off.
TUYA_TOGGLE_DOMAINS = frozenset({"light", "switch", "fan", "climate"})
# Tuya `ptz_control` values.
PTZ_DIRECTIONS = {"up": "0", "right": "2", "down": "4", "left": "6"}
TUYA_HOSTS = {"eu": "https://openapi.tuyaeu.com", "us": "https://openapi.tuyaus.com",
              "cn": "https://openapi.tuyacn.com", "in": "https://openapi.tuyain.com"}

ENTITY_ID = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
SERVICE = re.compile(r"^[a-z_]+$")
CAMERA_ID = re.compile(r"^camera\.[a-z0-9_]+$")

AREAS_TEMPLATE = (
    "{% set ns = namespace(m={}) %}{% for s in states %}{% set a = area_name(s.entity_id) %}"
    "{% if a %}{% set ns.m = dict(ns.m, **{s.entity_id: a}) %}{% endif %}{% endfor %}{{ ns.m | tojson }}"
)
DEVICES_TEMPLATE = (
    "{% set ns = namespace(m={}) %}{% for s in states %}{% set d = device_id(s.entity_id) %}"
    "{% if d %}{% set ns.m = dict(ns.m, **{s.entity_id: d}) %}{% endif %}{% endfor %}{{ ns.m | tojson }}"
)
POWER_UNITS = {"W": 1.0, "kW": 1000.0}
TUYA_TEMPLATE = (
    "{% set ns = namespace(out=[]) %}{% for e in integration_entities('tuya') %}"
    "{% set d = device_id(e) %}{% set ids = namespace(tuya=none) %}"
    "{% if d %}{% for i in device_attr(d, 'identifiers') %}{% if i[0] == 'tuya' %}{% set ids.tuya = i[1] %}"
    "{% endif %}{% endfor %}{% endif %}"
    "{% set cam = d is not none and (device_entities(d) | select('match', 'camera[.]') | list | count) > 0 %}"
    "{% set ns.out = ns.out + [{'entity_id': e, 'device_id': d, "
    "'device': (device_attr(d, 'name_by_user') or device_attr(d, 'name')) if d else none, "
    "'area': area_name(e), 'camera': cam, 'tuya_id': ids.tuya}] %}{% endfor %}{{ ns.out | tojson }}"
)


class HomeError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class HomeConfig:
    url: str
    token: str


def is_sensitive(entity_id: str, attributes: dict | None = None) -> bool:
    """Actions on these need explicit confirmation (`confirm: true`): security-relevant devices."""
    domain = entity_id.split(".")[0]
    if domain in ("lock", "alarm_control_panel", "siren"):
        return True
    return domain == "cover" and str((attributes or {}).get("device_class") or "") in ("garage", "door", "gate")


def is_camera_id(entity_id: str) -> bool:
    return bool(CAMERA_ID.match(entity_id))


# -- settings ------------------------------------------------------------------------

def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def config_file(cfg: Config) -> Path:
    return cfg.home_config_file


def read_config(cfg: Config) -> HomeConfig | None:
    """The owner's HA settings."""
    raw = _read_json(config_file(cfg))
    if not raw or not raw.get("token"):
        return None
    return HomeConfig(url=str(raw.get("url") or DEFAULT_URL).rstrip("/"), token=str(raw["token"]))


def _write_private(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    os.chmod(path, 0o600)


def write_config(cfg: Config, hc: HomeConfig | None, path: Path | None = None) -> None:
    """NOVA's own settings (mode 600), or forget them with None."""
    target = path or cfg.home_config_file
    if hc is None:
        target.unlink(missing_ok=True)
        return
    _write_private(target, {"url": hc.url, "token": hc.token})


def read_tuya(cfg: Config) -> dict | None:
    """Tuya cloud keys for pan/tilt: {access_id, access_secret, region}."""
    raw = _read_json(cfg.tuya_config_file)
    return raw if raw and raw.get("access_id") and raw.get("access_secret") else None


# -- the HA REST client ------------------------------------------------------------

async def _ha(out: Outbound, hc: HomeConfig, method: str, path: str, body=None):
    try:
        response = await out.request(method, f"{hc.url}{path}", reason="home.ha", timeout=15,
                                     headers={"Authorization": f"Bearer {hc.token}"},
                                     **({"json": body} if body is not None else {}))
    except httpx.HTTPError as exc:
        raise HomeError(f"Home Assistant unreachable at {hc.url}: {exc or type(exc).__name__}") from exc
    if response.status_code == 401:
        raise HomeError("Home Assistant rejected the token (401)", 401)
    if response.status_code >= 400:
        raise HomeError(f"Home Assistant {method} {path} → {response.status_code}: {response.text[:200]}")
    return json.loads(response.text) if response.text else None


async def status(out: Outbound, hc: HomeConfig) -> dict:
    found = await _ha(out, hc, "GET", "/api/config")
    return {"version": found.get("version"), "location": found.get("location_name")}


async def _areas(out: Outbound, hc: HomeConfig) -> dict:
    """entity_id → area name, through HA's template engine (REST has no area endpoint)."""
    try:
        found = await _ha(out, hc, "POST", "/api/template", {"template": AREAS_TEMPLATE})
    except (HomeError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


async def _devices(out: Outbound, hc: HomeConfig) -> dict:
    """entity_id → HA device id (template only); {} when HA cannot say."""
    try:
        found = await _ha(out, hc, "POST", "/api/template", {"template": DEVICES_TEMPLATE})
    except (HomeError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _when(stamp: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(stamp))
    except ValueError:
        return None


def _power_by_device(states: list[dict], devices: dict) -> dict[str, tuple[float, datetime | None]]:
    """Watts per device from its one power meter, with when the meter last reported.
    A device with no or several readable meters is left out."""
    readings: dict[str, list[tuple[float, datetime | None]]] = {}
    for s in states:
        attributes = s.get("attributes") or {}
        unit = attributes.get("unit_of_measurement")
        device = devices.get(s["entity_id"])
        if not device or not s["entity_id"].startswith("sensor.") or attributes.get("device_class") != "power" \
                or unit not in POWER_UNITS:
            continue
        try:
            watts = float(s.get("state")) * POWER_UNITS[unit]
        except (TypeError, ValueError):
            continue  # unavailable / unknown
        readings.setdefault(device, []).append(
            (round(watts, 1), _when(s.get("last_reported") or s.get("last_updated") or s.get("last_changed"))))
    return {d: r[0] for d, r in readings.items() if len(r) == 1}


def _fresh_power(power: dict, device: str | None, switch: dict) -> float | None:
    """The device's watts, only if its meter reported since the switch last changed. Tuya meters send a
    value only when it changes, so an older reading may be about before the switch flipped."""
    found = power.get(device or "")
    changed = _when(switch.get("last_changed"))
    if found is None or found[1] is None or changed is None or found[1] < changed:
        return None
    return found[0]


async def list_entities(out: Outbound, hc: HomeConfig) -> list[dict]:
    states, areas, devices = await asyncio.gather(_ha(out, hc, "GET", "/api/states"), _areas(out, hc),
                                                  _devices(out, hc))
    power = _power_by_device(states, devices)
    rows = []
    for s in states:
        domain = s["entity_id"].split(".")[0]
        attributes = s.get("attributes") or {}
        if domain not in CONTROLLABLE_DOMAINS and domain not in READ_ONLY_DOMAINS or attributes.get("hidden"):
            continue
        rows.append({
            "entity_id": s["entity_id"], "domain": domain,
            "name": str(attributes.get("friendly_name") or s["entity_id"]), "state": s.get("state"),
            "area": areas.get(s["entity_id"]), "attributes": attributes, "last_changed": s.get("last_changed"),
            "controllable": domain in CONTROLLABLE_DOMAINS, "sensitive": is_sensitive(s["entity_id"], attributes),
        })
        # a plug can be on while nothing behind it draws power: give switches and lights their meter
        watts = _fresh_power(power, devices.get(s["entity_id"]), s)
        if domain in ("switch", "light") and watts is not None:
            rows[-1]["power"] = watts
    rows.sort(key=lambda e: ((e["area"] or "~").casefold(), e["name"].casefold()))
    return rows


def compact(entity: dict) -> dict:
    """What agents get: no raw attributes, just the unit and device class."""
    attributes = entity.get("attributes") or {}
    row = {k: entity.get(k) for k in ("entity_id", "name", "area", "state", "controllable", "sensitive")}
    if attributes.get("unit_of_measurement"):
        row["unit"] = attributes["unit_of_measurement"]
    if attributes.get("device_class"):
        row["device_class"] = attributes["device_class"]
    return row


async def get_entity(out: Outbound, hc: HomeConfig, entity_id: str) -> dict:
    return await _ha(out, hc, "GET", f"/api/states/{entity_id}")


# -- actions (policy + log) ------------------------------------------------------------

def recent_actions(db: sqlite3.Connection, limit: int = 30) -> list[dict]:
    return [dict(r) for r in db.execute("SELECT * FROM home_actions ORDER BY id DESC LIMIT ?", (limit,))]


async def perform_action(db: sqlite3.Connection, out: Outbound, hc: HomeConfig, req: dict) -> dict:
    """Check against the policy, call the HA service on ONE entity, log the outcome."""
    entity_id = str(req.get("entity_id") or "")
    domain = entity_id.split(".")[0]
    service = str(req.get("service") or "")
    data = dict(req.get("data") or {}) if isinstance(req.get("data"), dict) else {}
    for key in ("entity_id", "area_id", "device_id"):  # data may never redirect the call
        data.pop(key, None)

    def log(ok: bool, message: str) -> None:
        db.execute("INSERT INTO home_actions (actor, run_id, entity_id, service, data, ok, message) "
                   "VALUES (?,?,?,?,?,?,?)",
                   (req.get("actor") or "agent", req.get("run_id"), entity_id, service,
                    json.dumps(data) if data else None, 1 if ok else 0, message))
        db.commit()

    def deny(message: str, code: int = 403):
        log(False, message)
        raise HomeError(message, code)

    if not ENTITY_ID.match(entity_id):
        deny(f'Invalid entity_id "{entity_id}"', 400)
    if not SERVICE.match(service):
        deny(f'Invalid service "{service}"', 400)
    if domain not in CONTROLLABLE_DOMAINS:
        deny(f'Domain "{domain}" is read-only through NOVA')
    if service in BLOCKED_SERVICES:
        deny(f'Service "{service}" is not allowed through NOVA')
    try:
        current = await get_entity(out, hc, entity_id)
    except HomeError:
        current = None
    if not current:
        deny(f"Unknown entity {entity_id}", 404)
    if is_sensitive(entity_id, current.get("attributes")) and req.get("confirm") is not True:
        deny(f"{entity_id} is security-sensitive ({domain}). Ask the user to confirm, then call again with "
             "confirm: true.", 409)
    try:
        await _ha(out, hc, "POST", f"/api/services/{domain}/{service}", {**data, "entity_id": entity_id})
    except HomeError as exc:
        log(False, str(exc))
        raise
    try:
        after = await get_entity(out, hc, entity_id)
    except HomeError:
        after = None
    log(True, f"state: {after['state']}" if after else "ok")
    return {"state": after["state"] if after else None}


# -- Tuya tiles and cameras --------------------------------------------------------------

async def _tuya_rows(out: Outbound, hc: HomeConfig) -> tuple[list[dict], dict]:
    rows, states = await asyncio.gather(_ha(out, hc, "POST", "/api/template", {"template": TUYA_TEMPLATE}),
                                        _ha(out, hc, "GET", "/api/states"))
    return rows or [], {s["entity_id"]: s for s in states}


def _clean(name: str) -> str:
    return " ".join(name.split())


async def tuya_devices(out: Outbound, hc: HomeConfig) -> list[dict]:
    """One on/off tile per Tuya light, socket, fan or thermostat; no cameras, child locks or hidden ones."""
    rows, by_id = await _tuya_rows(out, hc)
    primary = [r for r in rows
               if r["entity_id"] in by_id and not r.get("camera")
               and not (by_id[r["entity_id"]].get("attributes") or {}).get("hidden")
               and r["entity_id"].split(".")[0] in TUYA_TOGGLE_DOMAINS
               and not r["entity_id"].endswith("_child_lock")]
    per_device: dict[str, int] = {}
    for r in primary:
        if r.get("device_id"):
            per_device[r["device_id"]] = per_device.get(r["device_id"], 0) + 1
    # the plug's own power meter, when it has one (Tuya lists the meter as an entity of the same device)
    power = _power_by_device(list(by_id.values()), {r["entity_id"]: r["device_id"] for r in rows if r.get("device_id")})
    tiles = []
    for r in primary:
        s = by_id[r["entity_id"]]
        friendly = str((s.get("attributes") or {}).get("friendly_name") or r["entity_id"])
        # a device with one switchable entity reads better by its device name ("Ikea filtr", not "… Socket 1")
        name = r["device"] if r.get("device") and r.get("device_id") and per_device.get(r["device_id"]) == 1 \
            else friendly
        tiles.append({"entity_id": r["entity_id"], "domain": r["entity_id"].split(".")[0], "name": _clean(name),
                      "area": r.get("area"), "state": s.get("state")})
        watts = _fresh_power(power, r.get("device_id"), s)
        if watts is not None:
            tiles[-1]["power"] = watts
    return sorted(tiles, key=lambda t: t["name"].casefold())


async def tuya_cameras(out: Outbound, hc: HomeConfig, *, ptz_ready: bool) -> list[dict]:
    """Tuya cameras HA can reach, with their privacy switch and whether pan/tilt works."""
    rows, by_id = await _tuya_rows(out, hc)
    cameras = []
    for r in rows:
        s = by_id.get(r["entity_id"])
        if not r["entity_id"].startswith("camera.") or not s or s.get("state") == "unavailable":
            continue
        privacy = next((o["entity_id"] for o in rows
                        if o.get("device_id") and o["device_id"] == r.get("device_id")
                        and o["entity_id"].startswith("switch.") and o["entity_id"].endswith("_privacy_mode")), None)
        cameras.append({
            "entity_id": r["entity_id"],
            "name": _clean(str(r.get("device") or (s.get("attributes") or {}).get("friendly_name") or r["entity_id"])),
            "area": r.get("area"), "state": s.get("state"),
            "privacy": bool(privacy) and (by_id.get(privacy) or {}).get("state") == "on",
            "privacy_entity": privacy, "ptz": ptz_ready and bool(r.get("tuya_id")),
        })
    return sorted(cameras, key=lambda c: c["name"].casefold())


async def tuya_camera_device(out: Outbound, hc: HomeConfig, entity_id: str) -> str | None:
    """Tuya's own device id behind a camera entity, or None if it isn't a Tuya camera."""
    rows, _ = await _tuya_rows(out, hc)
    return next((r.get("tuya_id") for r in rows
                 if r["entity_id"] == entity_id and entity_id.startswith("camera.")), None)


async def snapshot(out: Outbound, hc: HomeConfig, entity_id: str) -> httpx.Response:
    """A camera's still image (the token stays here)."""
    try:
        return await out.request("GET", f"{hc.url}/api/camera_proxy/{entity_id}", reason="home.ha", timeout=12,
                                 headers={"Authorization": f"Bearer {hc.token}"})
    except httpx.HTTPError as exc:
        raise HomeError(f"Home Assistant unreachable at {hc.url}: {exc or type(exc).__name__}") from exc


# -- Tuya cloud: pan/tilt, which HA's Tuya integration does not expose -----------------------

def tuya_sign(keys: dict, method: str, path: str, body: str, token: str, t: str, nonce: str) -> str:
    to_sign = "\n".join([method, hashlib.sha256(body.encode()).hexdigest(), "", path])
    message = keys["access_id"] + token + t + nonce + to_sign
    return hmac.new(keys["access_secret"].encode(), message.encode(), hashlib.sha256).hexdigest().upper()


class TuyaCloud:
    """Signed Tuya IoT calls; the access token is kept until a minute before it expires."""

    def __init__(self, out: Outbound):
        self.out = out
        self._token: tuple[str, float] | None = None
        self._locks: dict[str, asyncio.Lock] = {}

    async def _call(self, keys: dict, method: str, path: str, body=None, token: str = ""):
        raw = "" if body is None else json.dumps(body, separators=(",", ":"))
        t, nonce = str(int(time.time() * 1000)), str(uuid.uuid4())
        headers = {"client_id": keys["access_id"], "t": t, "nonce": nonce, "sign_method": "HMAC-SHA256",
                   "sign": tuya_sign(keys, method, path, raw, token, t, nonce), "Content-Type": "application/json"}
        if token:
            headers["access_token"] = token
        host = TUYA_HOSTS.get(keys.get("region") or "eu", TUYA_HOSTS["eu"])
        try:
            response = await self.out.request(method, host + path, reason="home.tuya", timeout=10, headers=headers,
                                              **({"content": raw} if raw else {}))
            answer = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise HomeError(f"Tuya cloud did not answer: {exc}") from exc
        if not answer.get("success"):
            raise HomeError(f"Tuya cloud: {answer.get('msg') or 'error'} ({answer.get('code') or response.status_code})")
        return answer.get("result")

    async def _access_token(self, keys: dict) -> str:
        if self._token and self._token[1] > time.monotonic():
            return self._token[0]
        found = await self._call(keys, "GET", "/v1.0/token?grant_type=1")
        self._token = (found["access_token"], time.monotonic() + max(int(found.get("expire_time", 0)) - 60, 0))
        return self._token[0]

    async def send(self, keys: dict, device_id: str, commands: list[dict]) -> None:
        token = await self._access_token(keys)
        await self._call(keys, "POST", f"/v1.0/iot-03/devices/{_quote(device_id)}/commands",
                         {"commands": commands}, token)

    async def nudge(self, keys: dict, device_id: str, direction: str, step_s: float = 0.4) -> None:
        """One pan/tilt step, one at a time per camera; the stop is always sent."""
        lock = self._locks.setdefault(device_id, asyncio.Lock())
        async with lock:
            try:
                await self.send(keys, device_id, [{"code": "ptz_control", "value": PTZ_DIRECTIONS[direction]}])
                await asyncio.sleep(step_s)
            finally:
                await self.send(keys, device_id, [{"code": "ptz_stop", "value": True}])


def _quote(text: str) -> str:
    from urllib.parse import quote
    return quote(text, safe="")


# -- live view: WebRTC through HA's websocket (HA's go2rtc) ---------------------------------
# HLS cannot be used for Tuya: HA keeps the first short-lived RTSP URL and later streams 404.
# go2rtc fetches a fresh source for each WebRTC offer.

async def _ws_connect(url: str):
    import websockets
    return await websockets.connect(url, max_size=2**22)


class LiveViews:
    """Open live views: HA's websocket stays open for the stream; closing it ends the stream."""

    TTL_S = 30 * 60

    def __init__(self, connect=_ws_connect, out: Outbound | None = None, settle_s: float = 1.5,
                 deadline_s: float = 15.0):
        self.connect = connect
        self.out = out
        self.settle_s = settle_s
        self.deadline_s = deadline_s
        self.sessions: dict[str, tuple[object, asyncio.Task, asyncio.TimerHandle]] = {}

    async def start(self, hc: HomeConfig, entity_id: str, offer: str) -> dict:
        url = re.sub(r"^http", "ws", hc.url) + "/api/websocket"
        if self.out is not None:
            self.out.note(url.replace("ws", "http", 1), "home.ha")
        try:
            socket = await self.connect(url)
        except Exception as exc:
            raise HomeError(f"Home Assistant websocket unreachable at {url}: {exc}") from exc
        candidates: list[dict] = []
        try:
            async with asyncio.timeout(self.deadline_s):
                answer = await self._negotiate(socket, hc, entity_id, offer, candidates)
                # give go2rtc a moment to send its ICE candidates, then hand everything back at once
                end = time.monotonic() + self.settle_s
                while (left := end - time.monotonic()) > 0:
                    try:
                        message = json.loads(await asyncio.wait_for(socket.recv(), left))
                    except TimeoutError:
                        break
                    self._event(message, candidates)
        except TimeoutError:
            await socket.close()
            raise HomeError("Home Assistant did not answer the stream request in time") from None
        except HomeError:
            await socket.close()
            raise
        except Exception as exc:
            await socket.close()
            raise HomeError("Home Assistant closed the stream") from exc
        session = str(uuid.uuid4())
        drain = asyncio.create_task(self._drain(session, socket))
        timer = asyncio.get_running_loop().call_later(self.TTL_S, lambda: asyncio.ensure_future(self.close(session)))
        self.sessions[session] = (socket, drain, timer)
        return {"id": session, "answer": answer, "candidates": candidates}

    async def _negotiate(self, socket, hc: HomeConfig, entity_id: str, offer: str, candidates: list) -> str:
        while True:
            message = json.loads(await socket.recv())
            kind = message.get("type")
            if kind == "auth_required":
                await socket.send(json.dumps({"type": "auth", "access_token": hc.token}))
            elif kind == "auth_invalid":
                raise HomeError("Home Assistant rejected the token", 401)
            elif kind == "auth_ok":
                await socket.send(json.dumps({"id": 1, "type": "camera/webrtc/offer", "entity_id": entity_id,
                                              "offer": offer}))
            elif kind == "result" and not message.get("success"):
                raise HomeError((message.get("error") or {}).get("message") or "Home Assistant refused the stream")
            elif kind == "event":
                answer = self._event(message, candidates)
                if answer:
                    return answer

    @staticmethod
    def _event(message: dict, candidates: list) -> str | None:
        event = message.get("event") or {}
        if message.get("type") != "event":
            return None
        if event.get("type") == "error":
            raise HomeError(event.get("message") or "Camera stream error")
        if event.get("type") == "candidate" and event.get("candidate"):
            candidates.append(event["candidate"])
        if event.get("type") == "answer":
            return str(event.get("answer"))
        return None

    async def _drain(self, session: str, socket) -> None:
        """Keep reading (later candidates, pings) so the socket stays healthy; forget it once HA closes it."""
        try:
            while True:
                await socket.recv()
        except asyncio.CancelledError:
            raise
        except Exception:
            entry = self.sessions.pop(session, None)
            if entry:
                entry[2].cancel()
                await socket.close()

    async def close(self, session: str) -> None:
        entry = self.sessions.pop(session, None)
        if not entry:
            return
        socket, drain, timer = entry
        timer.cancel()
        drain.cancel()
        await socket.close()
