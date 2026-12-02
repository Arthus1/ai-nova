"""NOVA's Home API: status, devices, cameras, the action log, the connection and pan/tilt.
Writes come from NOVA's own page (same origin) or from a caller with NOVA's token (the MCP `home_*` tools)."""

from __future__ import annotations

import re
import sqlite3
from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from . import home, weather
from .config import Config
from .memapi import token_ok
from .net import Outbound

NOT_CONNECTED = "Home Assistant is not connected"


def router(cfg: Config, db: sqlite3.Connection, outbound: Outbound | None = None,
           live: home.LiveViews | None = None, cloud: home.TuyaCloud | None = None) -> APIRouter:
    api = APIRouter()
    outbound = outbound or Outbound()
    live = live or home.LiveViews(out=outbound)
    cloud = cloud or home.TuyaCloud(outbound)

    def error(exc: Exception) -> JSONResponse:
        code = exc.status if isinstance(exc, home.HomeError) else 502
        return JSONResponse({"error": str(exc)}, status_code=code)

    async def body_of(request: Request) -> dict | None:
        raw = await request.body()
        if not raw.strip():
            return {}
        try:
            data = await request.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    async def write(request: Request, local):
        """Run `local(body)`: the page (same origin) or a caller with the token."""
        page = "origin" in request.headers  # the Guard already refused any other origin
        body = await body_of(request)
        if body is None:
            return JSONResponse({"error": "Invalid JSON"}, status_code=400)
        if not page and not token_ok(cfg, request):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return await local(body)

    def connected() -> home.HomeConfig | None:
        return home.read_config(cfg)

    @api.get("/api/home/status")
    async def status():
        """Connection state for the Home room and agents. Never returns the token."""
        hc = connected()
        if hc is None:
            return {"configured": False, "connected": False, "url": home.DEFAULT_URL}
        try:
            found = await home.status(outbound, hc)
        except home.HomeError as exc:
            return {"configured": True, "connected": False, "url": hc.url, "error": str(exc),
                    "status": exc.status}
        return {"configured": True, "connected": True, "url": hc.url, **found}

    @api.post("/api/home/config")
    async def connect(request: Request):
        async def local(body: dict):
            token = str(body.get("token") or "").strip()
            if not token:
                return JSONResponse({"error": "token is required"}, status_code=400)
            url = (str(body.get("url") or "").strip() or home.DEFAULT_URL).rstrip("/")
            if not re.match(r"^https?://\S+$", url):
                return JSONResponse({"error": "Invalid URL"}, status_code=400)
            hc = home.HomeConfig(url, token)
            try:
                found = await home.status(outbound, hc)  # verified first
            except home.HomeError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            home.write_config(cfg, hc)
            return {"ok": True, **found}
        return await write(request, local)

    @api.delete("/api/home/config")
    async def disconnect(request: Request):
        async def local(_body: dict):
            home.write_config(cfg, None)
            return {"ok": True}
        return await write(request, local)

    @api.get("/api/home/entities")
    async def entities(domain: str = "", area: str = "", entity_id: str = "", compact: str = ""):
        """Devices and sensors, sorted by area. ?compact=1 trims attributes for agents."""
        hc = connected()
        if hc is None:
            return JSONResponse({"error": NOT_CONNECTED}, status_code=412)
        try:
            found = await home.list_entities(outbound, hc)
        except home.HomeError as exc:
            return error(exc)
        if domain:
            found = [e for e in found if e["domain"] == domain]
        if area:
            found = [e for e in found if (e["area"] or "").lower() == area.lower()]
        if entity_id:
            found = [e for e in found if e["entity_id"] == entity_id]
        return {"entities": [home.compact(e) for e in found] if compact else found}

    @api.get("/api/home/weather")
    async def weather_now():
        """The weather now and today's and the next two days' forecast, from HA's weather entity:
        {"weather": {...}} (`weather.read`), or {"weather": null} when HA has none."""
        hc = connected()
        if hc is None:
            return JSONResponse({"error": NOT_CONNECTED}, status_code=412)
        try:
            return {"weather": await weather.read(outbound, hc, date.today())}
        except home.HomeError as exc:
            return error(exc)

    @api.post("/api/home/action")
    async def action(request: Request):
        """Call a service on ONE entity through the policy: {entity_id, service, data?, actor?, run_id?, confirm?}"""
        async def local(body: dict):
            hc = connected()
            if hc is None:
                return JSONResponse({"error": NOT_CONNECTED}, status_code=412)
            req = {"entity_id": body.get("entity_id"), "service": body.get("service"),
                   "data": body.get("data") if isinstance(body.get("data"), dict) else None,
                   "actor": "ui" if body.get("actor") == "ui" else "agent",
                   "run_id": body.get("run_id") if isinstance(body.get("run_id"), str) else None,
                   "confirm": body.get("confirm") is True}
            try:
                result = await home.perform_action(db, outbound, hc, req)
            except home.HomeError as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=exc.status)
            return {"ok": True, **result}
        return await write(request, local)

    @api.get("/api/home/actions")
    async def actions(limit: str = "30"):
        """The log of device actions (page and agents), newest first."""
        try:
            n = min(200, max(int(limit), 1))
        except ValueError:
            n = 30
        return {"actions": home.recent_actions(db, n)}

    @api.get("/api/home/tuya")
    async def tuya():
        """Tuya on/off devices and Tuya cameras: the Home room's tiles."""
        hc = connected()
        if hc is None:
            return JSONResponse({"error": NOT_CONNECTED}, status_code=412)
        try:
            devices = await home.tuya_devices(outbound, hc)
            cameras = await home.tuya_cameras(outbound, hc, ptz_ready=home.read_tuya(cfg) is not None)
        except home.HomeError as exc:
            return error(exc)
        return {"devices": devices, "cameras": cameras}

    @api.get("/api/home/camera/snapshot")
    async def camera_snapshot(entity_id: str = ""):
        hc = connected()
        if hc is None:
            return JSONResponse({"error": NOT_CONNECTED}, status_code=412)
        if not home.is_camera_id(entity_id):
            return JSONResponse({"error": "Invalid camera"}, status_code=400)
        try:
            found = await home.snapshot(outbound, hc, entity_id)
        except home.HomeError as exc:
            return error(exc)
        if found.status_code >= 400:
            return JSONResponse({"error": f"No picture ({found.status_code})"}, status_code=502)
        return Response(found.content, media_type=found.headers.get("content-type", "image/jpeg"),
                        headers={"Cache-Control": "no-store"})

    @api.post("/api/home/camera/webrtc")
    async def camera_live(request: Request):
        """Start a live view: {entity_id, offer: <SDP>} → {id, answer: <SDP>, candidates}. Watching is a read."""
        if "origin" not in request.headers and not token_ok(cfg, request):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        hc = connected()
        if hc is None:
            return JSONResponse({"error": NOT_CONNECTED}, status_code=412)
        body = await body_of(request) or {}
        entity_id = str(body.get("entity_id") or "")
        offer = body.get("offer") if isinstance(body.get("offer"), str) else ""
        if not home.is_camera_id(entity_id):
            return JSONResponse({"error": "Invalid camera"}, status_code=400)
        if not offer.startswith("v=0"):
            return JSONResponse({"error": "Invalid SDP offer"}, status_code=400)
        try:
            return await live.start(hc, entity_id, offer)
        except home.HomeError as exc:
            return error(exc)

    @api.delete("/api/home/camera/webrtc")
    async def camera_live_stop(id: str = ""):
        await live.close(id)
        return {"ok": True}

    @api.post("/api/home/camera/ptz")
    async def camera_ptz(request: Request):
        """Nudge a Tuya camera one step: {entity_id, direction: up|down|left|right}."""
        async def local(body: dict):
            hc = connected()
            if hc is None:
                return JSONResponse({"error": NOT_CONNECTED}, status_code=412)
            keys = home.read_tuya(cfg)
            if keys is None:
                return JSONResponse({"error": "Tuya Cloud credentials are not set"}, status_code=412)
            entity_id, direction = str(body.get("entity_id") or ""), str(body.get("direction") or "")
            if not home.is_camera_id(entity_id):
                return JSONResponse({"error": "Invalid camera"}, status_code=400)
            if direction not in home.PTZ_DIRECTIONS:
                return JSONResponse({"error": "Invalid direction"}, status_code=400)
            try:
                device = await home.tuya_camera_device(outbound, hc, entity_id)
                if not device:
                    return JSONResponse({"error": "Not a Tuya camera"}, status_code=404)
                await cloud.nudge(keys, device, direction)
            except home.HomeError as exc:
                return JSONResponse({"error": str(exc)}, status_code=502)
            return {"ok": True}
        return await write(request, local)

    return api
