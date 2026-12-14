"""NOVA's memory API and tools (/api/memory/*): store, search, delete, batch, the user model, and the same
tools over MCP JSON-RPC at /api/memory/mcp. Callers need NOVA's token."""

from __future__ import annotations

import hmac
import json
import math
import os
import secrets
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from . import memstore
from .config import Config


# the memory tools; bin/nova-mcp.py serves the same list (a test keeps them equal)
TOOLS = [
    {
        "name": "memory_store",
        "description": "Store a conclusion, preference, or observation in persistent memory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "The fact or observation to store"},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "Topic tags"},
                "session_id": {"type": "string", "description": "Optional session ID"},
            },
            "required": ["content"],
        },
    },
    {
        "name": "memory_search",
        "description": "Search persistent memory using full-text search.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "limit": {"type": "number", "description": "Max results (default 10)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_get_user_model",
        "description": "Get a synthesized snapshot of what is known about the user.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "memory_batch",
        "description": "Atomic batch of memory operations. Use to free space and add new facts in one call when near budget.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "operations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "action": {"type": "string", "enum": ["store", "delete"], "description": "store or delete"},
                            "id": {"type": "string", "description": "ID of entry to delete (required for delete)"},
                            "content": {"type": "string", "description": "Content to store (required for store)"},
                            "tags": {"type": "array", "items": {"type": "string"}, "description": "Tags for store"},
                            "session_id": {"type": "string", "description": "Optional session ID for store"},
                        },
                        "required": ["action"],
                    },
                    "description": "Array of operations to execute atomically",
                },
            },
            "required": ["operations"],
        },
    },
    {
        "name": "memory_delete",
        "description": "Delete a memory entry by ID.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string", "description": "ID of the memory entry to delete"}},
            "required": ["id"],
        },
    },
]


def _limit(raw: object) -> int:
    try:
        value = float(raw if raw is not None else 10)
    except (TypeError, ValueError):
        return 10
    return min(math.floor(value), 100) if math.isfinite(value) and value >= 1 else 10


def _tags(raw: object) -> list[str]:
    return [str(t) for t in raw] if isinstance(raw, list) else []


def ensure_token(cfg: Config) -> None:
    """NOVA's token exists: made once (random, mode 600) when the file is missing."""
    path = cfg.token_path
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(secrets.token_urlsafe(32) + "\n")
    _write_token_header(cfg)


def _write_token_header(cfg: Config) -> None:
    """The token as a header line in its own file (mode 600), kept equal to the token file. Shell callers
    pass it with `curl -H @<file>`: a token written into the command itself lands in the process's
    arguments, which endpoint monitoring records."""
    try:
        token = cfg.token_path.read_text(encoding="utf-8").strip()
    except OSError:
        return
    path, line = cfg.token_header_path, f"{cfg.auth_headers[0]}: {token}\n"
    try:
        if path.read_text(encoding="utf-8") == line and path.stat().st_mode & 0o777 == 0o600:
            return
    except OSError:
        pass
    fresh = path.with_name(path.name + ".new")  # written apart and moved in: a reader never sees half a file
    fresh.unlink(missing_ok=True)
    fd = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(line)
    os.replace(fresh, path)


def given_token(cfg: Config, request: Request) -> str:
    """The token a caller sent: in one of NOVA's token headers, or ?token=."""
    for name in cfg.auth_headers:
        if request.headers.get(name):
            return request.headers[name]
    return request.query_params.get("token") or ""


def token_ok(cfg: Config, request: Request) -> bool:
    try:
        secret = cfg.token_path.read_text(encoding="utf-8").strip()
    except OSError:
        secret = ""
    return bool(secret) and hmac.compare_digest(secret.encode(), given_token(cfg, request).encode())


def router(cfg: Config) -> APIRouter:
    api = APIRouter()
    state: dict = {}

    def db():
        if "db" not in state:
            state["db"] = memstore.open_memory(cfg.memory_db)
        return state["db"]

    def refused(request: Request) -> JSONResponse | None:
        if not token_ok(cfg, request):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return None

    def call_tool(name: str, args: dict) -> str:
        if name == "memory_store":
            content = str(args.get("content") or "").strip()
            if not content:
                raise ValueError("content is required")
            session = args.get("session_id") if isinstance(args.get("session_id"), str) else None
            fact_id = memstore.store(db(), content, _tags(args.get("tags")), memstore.resolve_session(db(), session),
                                     budget_chars=cfg.memory_budget_chars)
            return f"Stored with id: {fact_id}"
        if name == "memory_search":
            results = memstore.search(db(), str(args.get("query") or ""), _limit(args.get("limit")))
            return json.dumps(results, indent=2)
        if name == "memory_get_user_model":
            return memstore.user_model(db())
        if name == "memory_batch":
            operations = args.get("operations") if isinstance(args.get("operations"), list) else []
            return "\n".join(memstore.batch(db(), operations, cfg.memory_budget_chars))
        if name == "memory_delete":
            fact_id = str(args.get("id") or "")
            if not fact_id:
                raise ValueError("id is required")
            return f"Deleted: {fact_id}" if memstore.delete(db(), fact_id) else f"Not found: {fact_id}"
        raise ValueError(f"Unknown tool: {name}")

    @api.get("/api/memory/search")
    async def search(request: Request):
        if (no := refused(request)) is not None:
            return no
        query = request.query_params.get("q")
        if not query:
            return JSONResponse({"error": "q is required"}, status_code=400)
        try:
            limit = int(request.query_params.get("limit") or "10")
        except ValueError:
            limit = 10
        return {"results": memstore.search(db(), query, limit)}

    @api.get("/api/memory/user-model")
    async def user_model(request: Request):
        if (no := refused(request)) is not None:
            return no
        return {"user_model": memstore.user_model(db())}

    @api.post("/api/memory/store")
    async def store(request: Request):
        if (no := refused(request)) is not None:
            return no
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "Invalid JSON"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "Invalid body"}, status_code=400)
        content = body.get("content")
        if not isinstance(content, str) or not content.strip():
            return JSONResponse({"error": "content is required"}, status_code=400)
        session = body.get("session_id") if isinstance(body.get("session_id"), str) else None
        tags = [t for t in body.get("tags") or [] if isinstance(t, str)] if isinstance(body.get("tags"), list) else []
        try:
            fact_id = memstore.store(db(), content.strip(), tags, memstore.resolve_session(db(), session),
                                     budget_chars=cfg.memory_budget_chars)
        except memstore.BudgetExceeded as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return JSONResponse({"id": fact_id}, status_code=201)

    @api.post("/api/memory/mcp")
    async def mcp(request: Request):
        if (no := refused(request)) is not None:
            return no
        try:
            msg = await request.json()
        except ValueError:
            return JSONResponse({"error": "Invalid JSON"}, status_code=400)
        msg = msg if isinstance(msg, dict) else {}
        is_rpc = msg.get("jsonrpc") == "2.0"
        method = str(msg.get("method") or "")
        msg_id = msg.get("id") if is_rpc else None
        if is_rpc and "id" not in msg:
            return Response(status_code=202)  # a notification expects no body

        def ok(result: dict) -> JSONResponse:
            return JSONResponse({"jsonrpc": "2.0", "id": msg_id, "result": result})

        def err(code: int, message: str) -> JSONResponse:
            return JSONResponse({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})

        if method == "initialize":
            answer = ok({"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                         "serverInfo": {"name": "nova-memory", "version": "1.0.0"}})
            answer.headers["Mcp-Session-Id"] = str(uuid.uuid4())
            return answer
        if method == "tools/list":
            return ok({"tools": TOOLS})
        if method == "tools/call":
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            try:
                return ok({"content": [{"type": "text", "text": call_tool(str(params.get("name") or ""), args)}]})
            except (ValueError, memstore.BudgetExceeded) as exc:
                return err(-32602, str(exc))
        return err(-32601, f"Method not found: {method}")

    return api
