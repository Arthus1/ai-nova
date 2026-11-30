"""/api/backlog: the vault's Backlog.md for the Backlog room (see backlog.py)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import backlog
from .backlog import BacklogError
from .config import Config


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def router(cfg: Config) -> APIRouter:
    api = APIRouter()

    def paths():
        if cfg.vault_dir is None:
            raise BacklogError("No vault is configured ([vault] dir in nova.toml).", 404)
        return cfg.vault_dir / backlog.BACKLOG_FILE, cfg.vault_dir / backlog.CONFIG_FILE

    def state() -> dict:
        list_path, config_path = paths()
        text, version = backlog.read(list_path)
        conf = backlog.parse_config(backlog.read(config_path)[0])
        return {"items": [i.as_dict() for i in backlog.parse(text or "", conf)], "categories": conf.categories,
                "default": conf.default, "version": version, "file": backlog.BACKLOG_FILE}

    async def body(request: Request) -> dict:
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise BacklogError("the body must be a JSON object")
        return data

    def index_of(data: dict) -> int:
        index = data.get("index")
        if not isinstance(index, int) or isinstance(index, bool):
            raise BacklogError("index required")
        return index

    async def edit(request: Request, change) -> JSONResponse | dict:
        """Read, change, write back unless Obsidian changed the file since the page read it."""
        try:
            data = await body(request)
            expected = data.get("version")
            if not isinstance(expected, str):
                raise BacklogError("version required: reload the backlog")
            list_path, config_path = paths()
            text, _ = backlog.read(list_path)
            conf = backlog.parse_config(backlog.read(config_path)[0])
            backlog.write(list_path, change(text or "", conf, data), expected)
            return state()
        except BacklogError as exc:
            return _error(exc.status, str(exc))

    @api.get("/api/backlog")
    async def listing():
        try:
            return state()
        except BacklogError as exc:
            return _error(exc.status, str(exc))

    @api.post("/api/backlog")
    async def add(request: Request):
        return await edit(request, lambda text, conf, d: backlog.add(
            text, str(d.get("text") or ""), d.get("category"), conf, d.get("notes")))

    @api.patch("/api/backlog")
    async def update(request: Request):
        def change(text, conf, d):
            patch = {k: d[k] for k in ("done", "text", "notes", "category") if k in d}
            return backlog.update(text, index_of(d), conf, **patch)
        return await edit(request, change)

    @api.delete("/api/backlog")
    async def delete(request: Request):
        return await edit(request, lambda text, conf, d: backlog.delete(text, index_of(d), conf))

    @api.post("/api/backlog/move")
    async def move(request: Request):
        return await edit(request, lambda text, conf, d: backlog.move(
            text, index_of(d), str(d.get("direction")), conf, d.get("position")))

    async def categories(request: Request, adding: bool):
        try:
            data = await body(request)
            list_path, config_path = paths()
            conf = backlog.parse_config(backlog.read(config_path)[0])
            name = str(data.get("name") or "")
            if adding:
                conf = backlog.add_category(conf, name)
            else:
                text, _ = backlog.read(list_path)
                used = sum(1 for i in backlog.parse(text or "", conf) if i.category == name.strip())
                if used:
                    raise BacklogError(f'Cannot remove "{name.strip()}": {used} backlog '
                                       f'{"item uses" if used == 1 else "items use"} it')
                conf = backlog.remove_category(conf, name)
            backlog.write(config_path, backlog.config_text(conf), None)
            return state()
        except BacklogError as exc:
            return _error(exc.status, str(exc))

    @api.post("/api/backlog/categories")
    async def add_category(request: Request):
        return await categories(request, True)

    @api.delete("/api/backlog/categories")
    async def remove_category(request: Request):
        return await categories(request, False)

    @api.post("/api/backlog/today")
    async def today(request: Request):
        try:
            data = await body(request)
            index = index_of(data)
            list_path, config_path = paths()
            text, _ = backlog.read(list_path)
            conf = backlog.parse_config(backlog.read(config_path)[0])
            item = next((i for i in backlog.parse(text or "", conf) if i.index == index), None)
            if item is None:
                raise BacklogError("Item not found. Reload the backlog.", 404)
            moment = backlog.now()
            name = backlog.daily_note_name(moment)
            note_path = cfg.vault_dir / name
            daily, daily_version = backlog.read(note_path)
            new, skipped = backlog.add_to_today(daily, item, moment)
            if not skipped:
                backlog.write(note_path, new, daily_version)
            return {"note": name, "skipped": skipped}
        except BacklogError as exc:
            return _error(exc.status, str(exc))

    return api
