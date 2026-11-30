"""NOVA's skills API (the paths, requests and answers the skill tools and hooks use).
Writes come from NOVA's own page (same origin) or from a caller with NOVA's token (MCP tools, the hook)."""

from __future__ import annotations

import asyncio
import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import skills
from .config import Config
from .memapi import token_ok
from .net import Outbound



def router(cfg: Config, db: sqlite3.Connection, outbound: Outbound | None = None) -> APIRouter:
    api = APIRouter()
    folders = skills.Folders.from_config(cfg)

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
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        if not page and not token_ok(cfg, request):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        # on the event loop: the nova.db connection is shared and must not be written from two threads
        status, answer = local(body)
        return JSONResponse(answer, status_code=status)

    @api.get("/api/skills")
    async def list_skills():
        skills.quarantine_dangerous(cfg, folders, db)  # on the loop (shared nova.db)
        found = await asyncio.to_thread(skills.list_skills, folders)
        return JSONResponse(found, headers={"Cache-Control": "no-store"})

    @api.get("/api/skills/detail")
    async def detail(id: str):
        """NOVA's own read for the Skills room: one skill, its text, scan findings and usage."""
        found = next((s for s in await asyncio.to_thread(skills.list_skills, folders) if s["id"] == id), None)
        if found is None:
            return JSONResponse({"error": "no such skill"}, status_code=404)
        text = skills.read_text(skills.Path(found["path"]))
        result = skills.scan(text)
        key = f"{found['source']}:{found['id']}"  # the trust key
        link = skills.linked_to(folders, skills.Path(found["path"]).parent) if found["source"] == "user" else None
        return {"skill": found, "text": text, "findings": [f.as_dict() for f in result.findings],
                "summary": result.summary, "usage": skills.usage_row(cfg, db, found["name"]),
                "trustKey": key, "trusted": key in skills.trust_keys(cfg, db), "linkedTo": link}

    @api.get("/api/plugins")
    async def plugins():
        return {"plugins": await asyncio.to_thread(skills.list_plugins, folders)}

    @api.get("/api/skills/candidates")
    async def candidates():
        return {"candidates": await asyncio.to_thread(skills.drafts, folders)}

    @api.get("/api/skills/trust")
    async def trusted():
        return {"trusted": skills.trust_keys(cfg, db)}

    @api.get("/api/skills/usage")
    async def usage():
        return {"usage": skills.usage_rows(cfg, db)}

    @api.get("/api/skills/usage/{name}")
    async def usage_one(name: str):
        return skills.usage_row(cfg, db, name)

    @api.get("/api/skills/top")
    async def top(limit: str = "10"):
        try:
            n = min(max(int(limit), 1), 50)
        except ValueError:
            n = 10
        return {"top": skills.top_skills(db, folders, n)}

    @api.post("/api/skills/scan")
    async def scan_all():
        return await asyncio.to_thread(skills.scan_all, folders)

    @api.post("/api/skills/manage")
    async def manage(request: Request):
        provenance = (request.headers.get("x-skill-provenance") or "").strip() or None
        return await write(request, lambda b: skills.manage(cfg, folders, db, str(b.get("action") or ""), b, provenance))

    @api.post("/api/skills/transition")
    async def transition(request: Request):
        return await write(request, lambda b: skills.transition(folders, str(b.get("skill_path") or ""),
                                                                 str(b.get("status") or "")))

    @api.post("/api/skills/restore")
    async def restore(request: Request):
        return await write(request, lambda b: skills.transition(folders, str(b.get("skill_path") or ""), "active"))

    @api.delete("/api/skills/delete")
    async def delete(request: Request):
        return await write(request, lambda b: skills.delete_skill(folders, str(b.get("skill_path") or "")),
                           method="DELETE")

    @api.post("/api/skills/candidates/{name}/approve")
    async def approve(name: str, request: Request):
        return await write(request, lambda b: skills.approve_draft(folders, name, str(b.get("skill_path") or "")))

    @api.delete("/api/skills/candidates")
    async def reject(request: Request):
        return await write(request, lambda b: skills.reject_draft(db, folders, str(b.get("skill_path") or ""),
                                                                   str(b.get("reason") or "")), method="DELETE")

    @api.post("/api/skills/trust")
    async def trust(request: Request):
        return await write(request, lambda b: skills.trust(cfg, folders, db, b.get("skillKey"), b.get("action")))

    def usage_write(name: str, work):
        def run(body: dict):
            if not name.strip():
                return 400, {"error": "skill name required"}
            if len(name) > 64 or not skills.NAME.match(name):
                return 400, {"error": "invalid skill name"}
            return work(body)
        return run

    @api.post("/api/skills/usage/{name}/use")
    async def use(name: str, request: Request):
        def work(_):
            skills.bump_usage(db, name, "use_count")
            return 200, {"ok": True, "skill_name": name}
        return await write(request, usage_write(name, work))

    @api.post("/api/skills/usage/{name}/pin")
    async def pin(name: str, request: Request):
        return await write(request, usage_write(name, lambda _: (200, {"ok": True, "skill_name": name,
                                                                        "pinned": skills.toggle_pin(db, name)})))

    @api.post("/api/skills/usage/{name}/absorb")
    async def absorb(name: str, request: Request):
        def work(body):
            into = body.get("absorbed_into")
            if not into or not isinstance(into, str):
                return 400, {"error": "absorbed_into is required"}
            skills.absorb(db, name, into)
            return 200, {"ok": True, "skill_name": name, "absorbed_into": into}
        return await write(request, usage_write(name, work))

    return api
