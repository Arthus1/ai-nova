"""The HTTP face of the core: a small JSON + SSE API and the static UI."""

from __future__ import annotations

import base64
import contextlib
import json

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse

import asyncio
import shutil
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from . import __version__, auth, authapi, backlogapi, commands, connections, homeapi, kitchenapi, memapi, overview, playerapi, projects, runcontext, runs, runskills, schedules, skillapi, skillscan, system, transcript, uploads, usage, voiceapi
from .backends import CHOICES, RunRefused, check_pin, terminal_command, valid_model
from .chat import skill_names
from .runner import record_receipt
from .brain import BrainError, Shelf
from .chat import (CONVERSATION_SOURCES, SCOPES, Deps, delete_conversations, deletable_conversations, run_turn,
                   without_chat_prefix)
from .config import Config
from .index import Index
from .memapi import ensure_token, token_ok
from .memory import remember
from .kitchenhttp import kitchen_ssl_context
from .net import Outbound
from .store import open_db
from .player import Player
from .terminals import Herdr
from .handsfree import HandsFree, wanted as hands_free_wanted
from .voice import Voice

MAX_QUESTION_CHARS = 4000
MAX_RUN_PROMPT_CHARS = 20000
# base64 grows a file by a third; the name and the JSON around it fit in the slack
UPLOAD_BODY_MAX = uploads.MAX_BYTES * 4 // 3 + 64 * 1024
RUN_POLL_S = 0.5
NO_SESSION = "This run has no agent session to continue. Restart it instead."
DEV_UI_PORT = 5173  # the Vite dev server, which proxies /api to the core

CSP = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "connect-src 'self'; worker-src 'self' blob:; media-src 'self' blob:; frame-ancestors 'none'"
)
# reachable on the LAN without a session: the login page and NOVA's (public) CA certificate
OPEN_ON_LAN = {("GET", "/login"), ("GET", "/login.js"), ("GET", "/nova-ca.pem"), ("POST", "/api/auth/login")}
SECURITY_HEADERS = [
    (b"content-security-policy", CSP.encode()),
    (b"x-content-type-options", b"nosniff"),
]


class Guard:
    """Known Host, same-origin JSON posts, security headers; on the LAN listener a session for everything."""

    def __init__(self, app, port: int, remote_port: int | None = None, remote_names: list[str] = (),
                 sessions=None, token_headers: tuple[str, ...] = ("X-Nova-Token",)):
        self.app = app
        self.token_headers = tuple(h.lower() for h in token_headers)
        names = ("127.0.0.1", "localhost")
        self.hosts = {f"{name}:{port}" for name in names}
        self.origins = {f"http://{name}:{p}" for name in names for p in (port, DEV_UI_PORT)}
        self.remote_port = remote_port
        self.remote_hosts = {f"{name}:{remote_port}" for name in remote_names}
        self.remote_origins = {f"https://{name}:{remote_port}" for name in remote_names}
        self.sessions = sessions

    def is_remote(self, scope) -> bool:
        server = scope.get("server")
        return bool(self.remote_port and server and server[1] == self.remote_port)

    def _reject_remote(self, scope, headers: dict) -> tuple[int, str] | None:
        if headers.get("host") not in self.remote_hosts:
            return 403, "forbidden host"
        method = scope["method"]
        if method not in ("GET", "HEAD", "OPTIONS"):
            origin = headers.get("origin")
            if not origin or origin not in self.remote_origins:
                return 403, "forbidden origin"
            if method == "POST" and headers.get("content-type", "").split(";")[0].strip() != "application/json":
                return 415, "POST bodies must be application/json"
        if (method, scope["path"]) in OPEN_ON_LAN:
            return None
        token = _cookie(headers.get("cookie", ""), auth.COOKIE)
        if self.sessions is not None and self.sessions.valid(token):
            return None
        if scope["path"].startswith("/api/") or method != "GET":
            return 401, "sign in first"
        return 302, "/login?next=" + quote(scope["path"], safe="/")

    def _reject(self, scope) -> tuple[int, str] | None:
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        if self.is_remote(scope):
            return self._reject_remote(scope, headers)
        # a page on another site that resolves its own name to 127.0.0.1 fails here
        if headers.get("host") not in self.hosts:
            return 403, "forbidden host"
        if scope["method"] == "POST":
            origin = headers.get("origin")
            if origin and origin not in self.origins:
                return 403, "forbidden origin"
            # JSON is not a "simple" content type, so another site cannot post it unasked; a custom
            # header (NOVA's token, as a session-end hook sends it) cannot be sent unasked either
            if (headers.get("content-type", "").split(";")[0].strip() != "application/json"
                    and not any(h in headers for h in self.token_headers)):
                return 415, "POST bodies must be application/json"
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket" and self.is_remote(scope):
            await send({"type": "websocket.close", "code": 1008})  # NOVA serves no websockets on the LAN
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                message["headers"] = list(message.get("headers", [])) + SECURITY_HEADERS
            await send(message)

        rejected = self._reject(scope)
        if rejected:
            status, message = rejected
            if status == 302:
                response = RedirectResponse(message, status_code=302)
            elif status == 401:
                response = JSONResponse({"error": "Sign in first."}, status_code=401)
            else:
                response = PlainTextResponse(message, status_code=status)
            await response(scope, receive, send_with_headers)
            return
        await self.app(scope, receive, send_with_headers)


def _cookie(header: str, name: str) -> str | None:
    for part in header.split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value
    return None


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


async def _body(request: Request) -> dict | None:
    try:
        body = await request.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def create_app(cfg: Config, *, shelf: Shelf | None = None,
               outbound: Outbound | None = None, home_live=None, kitchen=None, voice=None, remote_names: list[str] | None = None,
               jev=None, player=None, handsfree=None) -> FastAPI:
    """`remote_names`: the LAN names and addresses the HTTPS listener answers to (default: detected).
    `jev`: who sorts chat sentences into commands. True: the real Jev (it finds the owner's key, so tests
    pass a fake or nothing); None: only the fixed phrases are commands.
    `player`: tests pass one built on a fake mpv and a fake yt-dlp.
    `handsfree`: tests pass one built on `voice` with a fake listening process and a fake `pw-play`."""
    db = open_db(cfg.db_path)
    index = Index(db, cfg)
    index.refresh()
    kitchen_outbound = outbound or Outbound(verify=kitchen_ssl_context())  # a test's injected outbound wins
    outbound = outbound or Outbound()
    shelf = shelf or Shelf(cfg, outbound)

    async def do_remember(text: str, extra_tags: list[str] | None = None) -> dict:
        return await remember(cfg, outbound, index, text, extra_tags)

    if jev is True:
        from .jev import Jev
        jev = Jev(cfg, outbound)
    player = player or Player(cfg, outbound)  # starts nothing until the first "play"
    deps = Deps(db=db, cfg=cfg, index=index, shelf=shelf, outbound=outbound, remember=do_remember, jev=jev,
                player=player if cfg.player_enabled else None, herdr=Herdr())

    voice = voice or Voice(cfg)
    handsfree = handsfree or HandsFree(cfg, voice)  # starts nothing until it is switched on
    handsfree.deps = deps

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        handsfree.sweep()  # audio a crashed core may have left in memory
        # one Voice switch: listening starts the voice worker first, then listens
        starting = asyncio.create_task(handsfree.start()) if hands_free_wanted(cfg) else None
        await player.close()  # an mpv left over from a core that was killed
        try:
            yield
        finally:
            if starting is not None:
                starting.cancel()
                await asyncio.gather(starting, return_exceptions=True)
            await handsfree.stop()
            await voice.stop()
            await player.close()

    ensure_token(cfg)  # a fresh machine gets its token on the first start
    cfg.review_queue_dir.mkdir(parents=True, exist_ok=True)  # NOVA itself reads and writes the review queue
    skillscan.set_auth_headers(cfg.auth_headers)  # a skill that calls NOVA with its token is no exfiltration
    app = FastAPI(title="NOVA", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    sessions = auth.Sessions(cfg, days=cfg.remote_session_days)
    if cfg.remote_enabled:
        from .tls import default_names
        names = remote_names if remote_names is not None else default_names(list(cfg.remote_names))
        guard_args = {"remote_port": cfg.remote_port, "remote_names": names, "sessions": sessions}
    else:
        guard_args = {}
    app.add_middleware(Guard, port=cfg.port, token_headers=cfg.auth_headers, **guard_args)
    remote_port = cfg.remote_port if cfg.remote_enabled else None
    app.include_router(authapi.router(
        cfg, sessions, auth.Limiter(),
        lambda scope: bool(remote_port and scope.get("server") and scope["server"][1] == remote_port)))
    app.include_router(memapi.router(cfg))
    app.include_router(skillapi.router(cfg, db, outbound))
    if cfg.home_enabled:  # a module that is off has no routes at all
        app.include_router(homeapi.router(cfg, db, outbound, live=home_live))
    if cfg.kitchen_enabled:
        app.include_router(kitchenapi.router(cfg, db, kitchen_outbound, kitchen=kitchen))
    app.include_router(backlogapi.router(cfg))
    app.include_router(voiceapi.router(voice, handsfree))
    app.include_router(playerapi.router(player, cfg.player_enabled))
    app.state.voice = voice
    app.state.handsfree = handsfree
    app.state.kitchen_outbound = kitchen_outbound
    app.state.connections = connections.Connections(cfg, db, outbound, index_stale=index.stale,
                                                   refresh_index=index.refresh, version=__version__)

    @app.get("/api/connections")
    async def connections_now(request: Request, fresh: str = ""):
        return await request.app.state.connections.check(fresh=bool(fresh))
    app.state.deps = deps

    @app.get("/api/system")
    async def system_status():
        """The Overview's System section (see system.py): read-only, no token, nothing sent anywhere."""
        from . import skills as skill_store

        folders = skill_store.Folders.from_config(cfg)
        listed = await asyncio.to_thread(skill_store.list_skills, folders)
        mem = overview._memory(cfg)
        data = {
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "host": await asyncio.to_thread(system.host),
            "services": system.services(db),
            "schedules": system.schedule_summary(db),
            "skills": system.skill_summary(listed),
            "jev": await asyncio.to_thread(system.jev_today, list(cfg.jev_dirs)),
            "memory": {"used": mem["budget_used"], "budget": mem["budget"], "facts": mem["facts"]},
        }
        data["verdict"] = system.verdict({**data, "connections": app.state.connections.latest()})
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.get("/api/health")
    async def health():
        return {"ok": True, "version": __version__}

    @app.get("/api/graph")
    async def graph(scope: str = "brain"):
        if scope not in SCOPES:
            return _error(400, f"scope must be one of: {', '.join(SCOPES)}")
        if index.stale():
            index.refresh()
        return index.graph(scope)

    @app.get("/api/node")
    async def node(id: str):
        found = index.node(id)
        return found if found else _error(404, "no such node")

    @app.post("/api/index/refresh")
    async def refresh():
        return index.refresh()

    @app.post("/api/chat")
    async def chat(request: Request):
        body = await _body(request)
        if body is None:
            return _error(400, "the body must be a JSON object")
        text = body.get("text")
        if not isinstance(text, str) or not text.strip() or without_chat_prefix(text) == "":
            return _error(400, "text is required")
        if len(text) > MAX_QUESTION_CHARS:
            return _error(400, f"text is longer than {MAX_QUESTION_CHARS} characters")
        skill = body.get("skill")
        if skill is not None and not isinstance(skill, str):
            return _error(400, "skill must be a skill name")
        conversation_id = body.get("conversation_id")
        if not isinstance(conversation_id, str):
            conversation_id = None
        scope = body.get("scope", "brain")
        if scope not in SCOPES:
            return _error(400, f"scope must be one of: {', '.join(SCOPES)}")
        source = body.get("source", "you")
        if source not in CONVERSATION_SOURCES:
            return _error(400, f"source must be one of: {', '.join(CONVERSATION_SOURCES)}")
        outbound.begin_turn()

        async def events():
            async for name, data in run_turn(deps, conversation_id, text, run=body.get("run") is True,
                                               answer=body.get("answer") is True, scope=scope, skill=skill):
                if name == "conversation" and source != "you":  # preflight's test question: its own conversation
                    db.execute("UPDATE conversations SET source = ? WHERE id = ?", (source, data["id"]))
                    db.commit()
                yield f"event: {name}\ndata: {json.dumps(data)}\n\n"

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    @app.post("/api/commands/understand")
    async def understand_command(request: Request):
        """A dry run: how a sentence would be sorted. Nothing is carried out or kept."""
        body = await _body(request)
        text = body.get("text") if body else None
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_QUESTION_CHARS:
            return _error(400, "text is required")
        playing = await commands.is_playing(deps.player)
        return (await commands.understand(text, skill_names(db), deps.jev, shelf, playing)).as_dict()

    async def describe_brain() -> dict:
        # the brain answer is what the UI loads first: it also says which optional modules are on
        return {**await shelf.describe(), "modules": {"home": cfg.home_enabled, "kitchen": cfg.kitchen_enabled}}

    @app.get("/api/brain")
    async def brain():
        return await describe_brain()

    @app.post("/api/brain")
    async def switch_brain(request: Request):
        body = await _body(request) or {}
        try:
            await shelf.switch(str(body.get("id")))
        except KeyError:
            return _error(404, "that brain is not on offer right now")
        return await describe_brain()

    @app.post("/api/brain/load")
    async def load_brain():
        try:
            await shelf.get().load()
        except BrainError as exc:
            return _error(502, str(exc))
        return await describe_brain()

    @app.get("/api/conversations")
    async def conversations():
        rows = db.execute(
            "SELECT c.id, c.title, c.updated_at, c.source, count(t.id) AS turns FROM conversations c "
            "LEFT JOIN turns t ON t.conversation_id = c.id GROUP BY c.id "
            "ORDER BY c.updated_at DESC, c.rowid DESC LIMIT 200"
        ).fetchall()
        return [dict(row) for row in rows]

    @app.post("/api/conversations/delete")
    async def delete_conversations_now(request: Request):
        """Clean up conversations: {"scope": "automated" | "all"} or {"ids": [...]}; "dry_run": true only counts.
        A conversation waiting for a yes is kept (`kept`, with why)."""
        body = await _body(request)
        if body is None:
            return _error(400, "the body must be a JSON object")
        scope, ids = body.get("scope"), body.get("ids")
        if scope is not None and scope not in ("automated", "all"):
            return _error(400, "scope must be automated or all")
        if scope is None and not (isinstance(ids, list) and ids and len(ids) <= 5000
                                  and all(isinstance(i, str) for i in ids)):
            return _error(400, "give a scope or a list of conversation ids")
        waiting = {c for c, p in deps.pending.items()  # a yes-question past its two minutes waits no more
                   if p and time.time() - p.created <= commands.PENDING_S}
        delete, kept = deletable_conversations(db, waiting, scope, None if scope else ids)
        if body.get("dry_run") is True:
            return {"deleted": 0, "would_delete": len(delete), "kept": kept, "ids": []}
        done = delete_conversations(db, delete)
        return {"deleted": len(done), "kept": kept, "ids": done}

    @app.get("/api/conversations/{conversation_id}")
    async def conversation(conversation_id: str):
        head = db.execute("SELECT id, title, updated_at FROM conversations WHERE id = ?",
                          (conversation_id,)).fetchone()
        if head is None:
            return _error(404, "no such conversation")
        turns = []
        for row in db.execute("SELECT * FROM turns WHERE conversation_id = ? ORDER BY id",
                              (conversation_id,)):
            sources = []
            for node_id in json.loads(row["sources"]):
                found = db.execute("SELECT id, title, kind FROM nodes WHERE id = ?",
                                   (node_id,)).fetchone()
                sources.append(dict(found) if found
                               else {"id": node_id, "title": node_id, "kind": "gone"})
            turns.append({
                "id": row["id"], "route": row["route"], "question": row["question"],
                "answer": row["answer"], "sources": sources,
                "timings": json.loads(row["timings"]), "model": row["model"],
                "status": row["status"], "created_at": row["created_at"],
            })
        return {**dict(head), "turns": turns}

    # -- runs ----------------------------------------------------------------

    def run_json(run: runs.Run, alerts: dict | None = None) -> dict:
        alerts = runs.alerts(db, [run.id]) if alerts is None else alerts
        return {**run.as_dict(), "attachments": [public_upload(m) for m in run.attachment_list()],
                "alerts": alerts.get(run.id, []), "terminal_command": terminal_command(run, cfg)}

    def public_upload(meta: dict) -> dict:
        """What the page sees of an upload: no host paths."""
        return {k: meta[k] for k in ("id", "name", "kind", "size", "pages") if k in meta}

    @app.post("/api/uploads")
    async def upload_file(request: Request):
        try:
            length = int(request.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length > UPLOAD_BODY_MAX:
            return _error(413, "That file is larger than 10 MB.")
        body = await _body(request)
        if body is None:
            return _error(400, "the body must be a JSON object")
        name, data = body.get("name"), body.get("data")
        if not isinstance(name, str) or not name.strip() or not isinstance(data, str):
            return _error(400, "name and data (base64) are required")
        try:
            raw = base64.b64decode(data, validate=True)
        except ValueError:
            return _error(400, "data must be base64")
        try:
            meta = uploads.save(cfg.uploads_dir, name, raw)
        except uploads.UploadError as e:
            return _error(400, str(e))
        return JSONResponse(public_upload(meta), status_code=201)

    @app.get("/api/uploads/{upload_id}")
    def get_upload(upload_id: str):
        meta = uploads.find(cfg.uploads_dir, upload_id)
        if meta is None or not Path(meta["path"]).is_file():
            return _error(404, "no such file")
        return FileResponse(meta["path"], media_type=uploads.media_type(meta),
                            content_disposition_type="inline", filename=meta["name"])

    @app.delete("/api/uploads/{upload_id}")
    def delete_upload(upload_id: str):
        if uploads.find(cfg.uploads_dir, upload_id) is None:
            return _error(404, "no such file")
        if uploads.in_use(db, upload_id):
            return _error(409, "A run uses this file, so it stays.")
        uploads.remove(cfg.uploads_dir, upload_id)
        return Response(status_code=204)

    def attached(ids) -> list[dict] | str:
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            return "attachments must be a list of upload ids"
        if len(ids) > uploads.MAX_FILES:
            return f"A run takes at most {uploads.MAX_FILES} files."
        found = [uploads.find(cfg.uploads_dir, i) for i in ids]
        if any(m is None for m in found):
            return "One of the attached files is no longer there. Attach it again."
        return found  # type: ignore[return-value]

    def queue(**fields) -> JSONResponse:
        if not runs.runner_alive(db):
            return _error(409, runs.RUNNER_DOWN)
        return JSONResponse(run_json(runs.create_run(db, **fields)), status_code=201)

    def find(run_id: str) -> runs.Run | None:
        return runs.get_run(db, run_id)

    def chosen_skills(body: dict, legacy: bool = False) -> str | None | JSONResponse:
        """The skills a run asks for, joined (None for none); `legacy`: the single `skill` key also counts."""
        if "skills" in body:
            wanted = body["skills"]
            if not isinstance(wanted, list) or not all(isinstance(s, str) for s in wanted):
                return _error(400, "skills must be a list of skill names")
            wanted = list(dict.fromkeys(s.strip() for s in wanted if s.strip()))
        else:
            wanted = [body["skill"]] if legacy and body.get("skill") else []
        if not wanted:
            return None  # most replies name none: no need to list the skills
        if len(wanted) > runskills.MAX_SKILLS:
            return _error(400, f"a run can use at most {runskills.MAX_SKILLS} skills")
        known = skill_names(db) | {s["id"] for s in runskills.catalog(cfg)}
        unknown = [s for s in wanted if s not in known]
        if unknown:
            return _error(400, f"there is no skill called {unknown[0]!r}")
        return runskills.join(wanted)

    @app.post("/api/runs")
    async def create_run(request: Request):
        body = await _body(request)
        if body is None:
            return _error(400, "the body must be a JSON object")
        prompt = body.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return _error(400, "prompt is required")
        if len(prompt) > MAX_RUN_PROMPT_CHARS:
            return _error(400, f"prompt is longer than {MAX_RUN_PROMPT_CHARS} characters")
        mode = body.get("mode") or "agent"
        if mode not in ("agent", "ask"):
            return _error(400, "mode must be agent or ask")
        backend = body.get("backend") or "auto"
        if backend not in CHOICES:
            return _error(400, "backend must be " + ", ".join(CHOICES[:-1]) + " or " + CHOICES[-1])
        try:
            check_pin(cfg, backend)
        except RunRefused as exc:
            return _error(400, str(exc))
        model = body.get("model") or None
        if model is not None and not (isinstance(model, str) and valid_model(model)):
            return _error(400, "that model name is not allowed")
        skill = chosen_skills(body, legacy=True)
        if isinstance(skill, JSONResponse):
            return skill
        workspace = body.get("workspace") or None
        if workspace is not None and not (isinstance(workspace, str) and Path(workspace).expanduser().is_dir()):
            return _error(400, "the workspace folder does not exist")
        conversation_id = body.get("conversation_id") if isinstance(body.get("conversation_id"), str) else None
        files = attached(body.get("attachments") or [])
        if isinstance(files, str):
            return _error(400, files)
        source = body.get("source") or "you"
        if source not in ("you", "check"):  # preflight marks its test runs; the rest are set by NOVA itself
            return _error(400, "source must be you or check")
        project_id = body.get("project_id") or None
        if project_id is not None:
            if workspace is not None:
                return _error(400, "a run works in a folder or a project, not both")
            project = projects.get_project(db, project_id) if isinstance(project_id, str) else None
            if project is None:
                return _error(400, f"there is no project called {project_id!r}")
            # a plan-only run never needs branches: it reads the owner's checkouts in place
            return project_run(project, mode == "ask" or body.get("in_place") is True,
                               prompt=prompt.strip(), skill=skill, mode=mode, backend_choice=backend,
                               model_choice=model, conversation_id=conversation_id, attachments=files,
                               source=source)
        return queue(prompt=prompt.strip(), skill=skill, mode=mode, backend_choice=backend, model_choice=model,
                     workspace=str(Path(workspace).expanduser()) if workspace else None,
                     conversation_id=conversation_id, attachments=files, source=source)

    def project_run(project: projects.Project, in_place: bool, **fields) -> JSONResponse:
        """A run with a change of its own; the change id is the run id."""
        if not runs.runner_alive(db):
            return _error(409, runs.RUNNER_DOWN)
        run_id = runs.new_run_id()
        change = projects.open_change(db, cfg, project, run_id, in_place)
        return queue(**fields, workspace=str(change.folder), change_id=run_id, run_id=run_id)

    @app.post("/api/agent/trigger")
    async def agent_trigger(request: Request):
        """Queue a run by skill, for scripts (the memory pass queues its follow-up here). Answers with
        one server-sent event that carries the run id."""
        if not token_ok(cfg, request):
            return _error(401, "Unauthorized")
        body = await _body(request)
        if body is None:
            return _error(400, "the body must be a JSON object")
        text = body.get("input")
        if not isinstance(text, str) or not text.strip():
            return _error(400, "input is required")
        if len(text) > MAX_RUN_PROMPT_CHARS:
            return _error(400, f"input is longer than {MAX_RUN_PROMPT_CHARS} characters")
        names = body.get("skillNames", [])
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            return _error(400, "skillNames must be a list of skill names")
        known = skill_names(db)
        unknown = [n for n in names if n not in known]
        if unknown:
            return _error(400, f"there is no skill called {unknown[0]!r}")
        model = body.get("model")
        model = model.strip() if isinstance(model, str) and model.strip() and model.strip() != "auto" else None
        if model is not None and not valid_model(model):
            return _error(400, "that model name is not allowed")
        backend = body.get("agent_backend")
        backend = backend if backend in CHOICES else "auto"
        try:
            check_pin(cfg, backend)
        except RunRefused as exc:
            return _error(400, str(exc))
        if not runs.runner_alive(db):
            return _error(409, runs.RUNNER_DOWN)
        # NOVA names one skill per run; a second one is named in the prompt
        prompt = text.strip()
        if len(names) > 1:
            prompt = f"Also use: {', '.join(f'`{n}`' for n in names[1:])}.\n\n{prompt}"
        run = runs.create_run(db, prompt=prompt, skill=names[0] if names else None, backend_choice=backend,
                              model_choice=model, source="script")
        event = f"event: queued\ndata: {json.dumps({'runId': run.id, 'id': run.id, 'status': 'queued'})}\n\n"
        return StreamingResponse(iter([event]), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    @app.get("/api/runs/skills")
    async def run_skills():
        """The skills a run can use, with a one-line summary each (the New run picker)."""
        return JSONResponse(await asyncio.to_thread(runskills.catalog, cfg), headers={"Cache-Control": "no-store"})

    @app.post("/api/runs/delete")
    async def delete_runs(request: Request):
        """Clean up finished runs: {"scope": "automated" | "all"} or {"ids": [...]}; {"dry_run": true} only
        counts. Running runs and runs of an open project change are kept (listed with why)."""
        body = await _body(request) or {}
        scope, ids = body.get("scope"), body.get("ids")
        if scope not in (None, "automated", "all"):
            return _error(400, "scope is automated or all")
        if scope is None and (not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids)):
            return _error(400, "give a scope or a list of run ids")
        # a stopped or finished run whose change holds nothing (no commits, no edits) need not wait for Discard
        idle = [change_and_project(cid) for cid in runs.idle_open_changes(db)]
        empty = await asyncio.to_thread(
            lambda: {c.id for c, p in idle if c is not None and projects.empty(c, p)})
        delete, kept = runs.deletable(db, scope, ids, empty)
        if body.get("dry_run") is True:
            return {"deleted": 0, "would_delete": len(delete), "kept": kept, "ids": []}
        closing = {run.change_id for run in delete if run.change_id in empty}
        for change_id in sorted(closing):  # discard first: a change that will not close keeps its runs
            try:
                await on_own_connection(projects.discard, change_id)
            except projects.ProjectError:
                pass
            now = projects.get_change(db, change_id)
            if now is not None and now.state == "open":
                kept += [{"id": run.id, "why": "its project change could not be discarded"}
                         for run in delete if run.change_id == change_id]
                delete = [run for run in delete if run.change_id != change_id]
        doomed = runs.delete_runs(db, [run.id for run in delete])

        def sweep() -> None:  # the prompt, the agent's raw output and stderr of each deleted run
            for run_id in doomed:
                if runs.RUN_ID.fullmatch(run_id):
                    shutil.rmtree(cfg.runs_dir / run_id, ignore_errors=True)

        await asyncio.to_thread(sweep)
        return {"deleted": len(doomed), "kept": kept, "ids": doomed}

    @app.get("/api/runs/sessions")
    async def run_sessions(q: str = "", limit: int = 50):
        """Past sessions (a run with its replies and resumes), newest first; `q` finds the ones that mention it."""
        found = runs.search_sessions(db, q[:200], max(1, min(limit, 200)))
        every = runs.alerts(db, [s["latest"].id for s in found])
        return JSONResponse([{**s, "latest": run_json(s["latest"], every)} for s in found],
                            headers={"Cache-Control": "no-store"})

    def workspace_listing() -> dict:
        every = runs.alerts(db)
        return {"workspaces": [{**w, "sessions": [{**s, "latest": run_json(s["latest"], every)} for s in w["sessions"]]}
                               for w in runs.workspaces(db, cfg.runs_workspace)]}

    @app.get("/api/runs/workspaces")
    async def run_workspaces():
        """The Runs sidebar: workspaces (projects, folders, automated) with their conversations, newest first."""
        return JSONResponse(workspace_listing(), headers={"Cache-Control": "no-store"})

    @app.post("/api/runs/workspaces")
    async def add_run_workspace(request: Request):
        """Add a folder as a workspace: {"path": "~/projects/x"}."""
        path = (await _body(request) or {}).get("path")
        if not isinstance(path, str) or not path.strip():
            return _error(400, "give the folder as a path")
        folder = Path(path.strip()).expanduser()
        if not folder.is_absolute():
            return _error(400, "the path must be absolute (or start with ~)")
        if not folder.is_dir():
            return _error(400, "that is not an existing folder")
        runs.add_workspace(db, str(folder.resolve()))
        return workspace_listing()

    @app.delete("/api/runs/workspaces")
    async def remove_run_workspace(request: Request, path: str = ""):
        """Remove an added folder ({"path"} in the body or query); its conversations stay."""
        path = (await _body(request) or {}).get("path", path)
        if not isinstance(path, str) or not path.strip():
            return _error(400, "give the folder as a path")
        folder = Path(path.strip()).expanduser()
        runs.remove_workspace(db, str(folder.resolve() if folder.is_absolute() else folder))
        return workspace_listing()

    @app.get("/api/runs/sessions/{run_id}")
    async def run_session(run_id: str):
        """One conversation as a thread: every run linked to `run_id`, oldest first."""
        thread = runs.thread(db, run_id)
        if thread is None:
            return _error(404, "no such run")
        space = runs.workspace_for(db, thread[0], cfg.runs_workspace)
        every = runs.alerts(db, [r.id for r in thread])
        kept = {r.id for r in runs.path(thread)}
        return JSONResponse({"session": thread[0].id, "workspace": space["key"],
                             "runs": [{**run_json(r, every), "reverted": r.id not in kept} for r in thread]}, headers={"Cache-Control": "no-store"})

    @app.get("/api/runs/{run_id}/context")
    async def run_context(run_id: str):
        """How full the context of the conversation holding `run_id` is, and what filled it."""
        def work():
            """Every event of the conversation is read: off the event loop, on a connection of its own."""
            own = open_db(cfg.db_path)
            try:
                thread = runs.thread(own, run_id)
                if thread is None:
                    return None
                found = runcontext.summarise(thread, {r.id: runs.events_after(own, r.id, 0) for r in thread})
                if found["used"] is not None and found["limit"] is None:
                    # Claude names the window only when a run ends: until then, what it said for this model before
                    found["limit"] = runs.known_window(own, found["backend"], found["model"])
                    found["limit_earlier"] = found["limit"] is not None
                change = projects.get_change(own, thread[-1].change_id) if thread[-1].change_id else None
                found["fresh_next"] = change is not None and change.state != "open"
                return found
            finally:
                own.close()
        found = await asyncio.to_thread(work)
        if found is None:
            return _error(404, "no such run")
        return JSONResponse(found, headers={"Cache-Control": "no-store"})

    @app.get("/api/runs/{run_id}/transcript")
    async def run_transcript(run_id: str, item: int | None = None, compactions: int | None = None):
        """The newest messages in the agent's context (Claude sessions only), or one in full with `?item=`.
        `compactions` says which context the caller's list came from: another one is a 409."""
        gone = {"available": False, "reason": "The session file is no longer on this machine."}

        def work():
            """The session file can be huge: read off the event loop, on a connection of its own."""
            own = open_db(cfg.db_path)
            try:
                thread = runs.thread(own, run_id)
            finally:
                own.close()
            if thread is None:
                return 404, "no such run"
            session = thread[-1].session_id
            if not session:
                return 200, {"available": False, "reason": "This conversation has no agent session yet."}
            if session.startswith("ses_"):
                return 200, {"available": False, "reason": "Only Claude conversations keep a session file NOVA can read."}
            try:
                path = transcript.find_session(cfg.claude_projects, session)
                if path is None:
                    return 200, gone
                if item is not None:
                    one, now = transcript.read_item(path, item)
                    if compactions is not None and compactions != now:
                        return 409, "the context changed"
                    return (200, one) if one else (404, "no such item")
                items, chars, earlier, now = transcript.read_items(path)
            except OSError:
                return 200, gone
            return 200, {"available": True, "compactions": now, "chars": chars, "earlier": earlier, "items": items}
        status, found = await asyncio.to_thread(work)
        if status != 200:
            return _error(status, found)
        return JSONResponse(found, headers={"Cache-Control": "no-store"})

    @app.get("/api/runs")
    async def list_runs():
        every = runs.alerts(db)
        return [run_json(run, every) for run in runs.list_runs(db)]

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: str):
        run = find(run_id)
        if run is None:
            return _error(404, "no such run")
        return {"run": run_json(run), "events": runs.events_after(db, run_id, 0)}

    @app.get("/api/runs/{run_id}/outcome")
    async def run_outcome(run_id: str):
        run = find(run_id)
        if run is None:
            return _error(404, "no such run")
        card = runs.outcome(db, run)
        change = projects.get_change(db, run.change_id) if run.change_id else None
        if change is not None:
            try:
                status = await on_own_connection(lambda _own, ch, project: projects.status(ch, project), change.id)
                # an in-place change has no branch to compare with: unknown, not 0
                files = None if change.in_place else sum(len(r["files"]) for r in status["repos"])
            except Exception:  # noqa: BLE001 - the project is gone or git failed: still give the card
                files = None
            card["change"] = {"id": change.id, "state": change.state, "in_place": change.in_place,
                              "files_changed": files}
        return card

    @app.get("/api/runs/{run_id}/events")
    async def run_events(run_id: str, request: Request, after: int = 0):
        if find(run_id) is None:
            return _error(404, "no such run")

        async def stream():
            seen, last = after, None
            while True:
                run = find(run_id)
                if run is None:
                    return
                current = run_json(run)
                if current != last:
                    last = current
                    yield f"event: run\ndata: {json.dumps(current)}\n\n"
                for event in runs.events_after(db, run_id, seen):
                    seen = event["seq"]
                    yield f"event: step\ndata: {json.dumps(event)}\n\n"
                if run.status in runs.FINAL or await request.is_disconnected():
                    return
                await asyncio.sleep(RUN_POLL_S)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    @app.post("/api/runs/{run_id}/stop")
    async def stop_run(run_id: str):
        run = find(run_id)
        if run is None:
            return _error(404, "no such run")
        was_queued = run.status == "queued"
        run = runs.request_stop(db, run_id)
        if was_queued and run.status == "cancelled":
            record_receipt(db, run)  # tell a chat that its run never started
        return run_json(run)  # final or already cancelling: nothing to do

    def switches(run: runs.Run, backend: str | None) -> bool:
        """Does `backend` move the conversation to an agent that cannot resume this run's session?
        Automatic never does (the runner reads the session's owner); claude and ollama share sessions."""
        prev = run.backend or run.backend_choice
        return bool(backend) and "auto" not in (backend, prev) and backend != prev and {backend, prev} != {"claude", "ollama"}

    def follow_up(run: runs.Run, prompt: str, backend: str | None = None, model: str | None = None,
                  skill: str | None = None, mode: str | None = None,
                  attachments: list[dict] | None = None, resume_at: str | None = None) -> JSONResponse:
        """A new run in the same agent session, on the backend that owns the session (or the one picked).
        `resume_at`: continue the session as it was after that answer, in a new session (going back)."""
        prev = run.backend or run.backend_choice
        if backend and backend != prev:
            backend_choice, model_choice = backend, model
        else:
            backend_choice = prev
            model_choice = model or run.model or run.model_choice
        # another agent cannot resume this session: the runner passes the conversation along as text instead
        session_id = None if switches(run, backend) else run.session_id
        if resume_at is None and session_id and runs.unforked(db, run):
            resume_at = run.resume_at  # the go-back never got its own session: continuing it must not resume all of the old one
        mode = mode or run.mode
        change = projects.get_change(db, run.change_id) if run.change_id else None
        # a plan-only change is in place (the owner's own checkouts): leaving plan-only there must not edit them
        leaving = change is not None and change.in_place and run.mode == "ask" and mode == "agent"
        if change is not None and (change.state != "open" or leaving):
            # merged, discarded or left plan-only: the reply gets a fresh change (and no session:
            # a session belongs to its folder; the runner hands the conversation over as text)
            project = projects.get_project(db, change.project_id)
            if project is None:
                return _error(409, "This run's project no longer exists.")
            return project_run(project, change.in_place and not leaving, prompt=prompt, skill=skill, mode=mode,
                               backend_choice=backend_choice, model_choice=model_choice, session_id=None,
                               parent_run_id=run.id, conversation_id=run.conversation_id, source=run.source,
                               attachments=attachments, follow_up=True)
        return queue(prompt=prompt, skill=skill, mode=mode, backend_choice=backend_choice,
                     model_choice=model_choice, workspace=run.workspace,
                     session_id=session_id, parent_run_id=run.id, conversation_id=run.conversation_id, source=run.source,
                     change_id=run.change_id, attachments=attachments, follow_up=True,
                     resume_at=resume_at if session_id else None)

    def newer(run: runs.Run) -> JSONResponse | None:
        """Refuse an action on a run that is not the conversation's newest: its child would leave the newer
        messages, which the agent remembers, greyed out."""
        thread = runs.thread(db, run.id)
        if thread and thread[-1].id != run.id:
            return _error(409, "This conversation has newer messages: open it again and use its last message.")
        return None

    def resumes(run: runs.Run, backend: str | None, mode: str | None) -> bool:
        """Will `follow_up` pass this run's session on? (the same tests, in the same order)"""
        change = projects.get_change(db, run.change_id) if run.change_id else None
        leaving = change is not None and change.in_place and run.mode == "ask" and (mode or run.mode) == "agent"
        return not switches(run, backend) and (change is None or (change.state == "open" and not leaving))

    def went_back_to(run: runs.Run) -> str | None:
        """The agent's answer that ends `run`, read off the session file (off the event loop); None when
        the file or the answer is gone."""
        path = transcript.find_session(cfg.claude_projects, run.session_id)
        try:
            return transcript.last_answer(path, run.finished_at) if path and run.finished_at else None
        except OSError:
            return None

    def picked(body: dict) -> tuple[str | None, str | None, str | None, str | None, list[dict]] | JSONResponse:
        """The backend, model, skills, mode (None for each it leaves out) and files of a reply or resume."""
        backend = body.get("backend") or None
        if backend is not None:
            if backend not in CHOICES:
                return _error(400, "backend must be " + ", ".join(CHOICES[:-1]) + " or " + CHOICES[-1])
            try:
                check_pin(cfg, backend)
            except RunRefused as exc:
                return _error(400, str(exc))
        model = body.get("model") or None
        if model is not None and not (isinstance(model, str) and valid_model(model)):
            return _error(400, "that model name is not allowed")
        skill = chosen_skills(body)
        if isinstance(skill, JSONResponse):
            return skill
        mode = body.get("mode") or None
        if mode not in (None, "agent", "ask"):
            return _error(400, "mode must be agent or ask")
        files = attached(body.get("attachments") or [])
        if isinstance(files, str):
            return _error(400, files)
        return backend, model, skill, mode, files

    @app.post("/api/runs/{run_id}/reply")
    async def reply_run(run_id: str, request: Request):
        run = find(run_id)
        if run is None:
            return _error(404, "no such run")
        body = await _body(request) or {}
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            return _error(400, "text is required")
        choice = picked(body)
        if isinstance(choice, JSONResponse):
            return choice
        back = body.get("back", False)
        if not isinstance(back, bool):
            return _error(400, "back must be true or false")
        thread = runs.thread(db, run_id) or [run]
        if thread[-1].id != run.id and not back:
            # the conversation has one line the agent remembers: a reply from a page that is behind
            # (it has not loaded the newest message yet) joins the end of it and forgets nothing
            run = thread[-1]
        elif thread[-1].id != run.id:  # asked for: the conversation goes back to before the next message
            if thread[-1].status not in runs.FINAL:
                return _error(409, "Wait for the conversation to finish, or stop it first.")
            if not run.session_id and not switches(run, choice[0]):
                return _error(409, NO_SESSION)
            at = None
            if resumes(run, choice[0], choice[3]):
                if runs.is_compact(run):  # the cut would fall before the compaction and undo it
                    return _error(409, "Go back to before the Compact message instead.")
                if (run.backend or run.backend_choice) not in ("claude", "ollama") or run.session_id.startswith("ses_"):
                    return _error(409, "Only a Claude conversation can go back to an earlier message.")
                at = run.resume_at if runs.unforked(db, run) else await asyncio.to_thread(went_back_to, run)
                if at is None:
                    return _error(409, "The agent's record of that message is no longer on this machine, so NOVA cannot go back to it.")
            return follow_up(run, text.strip(), *choice, resume_at=at)
        active = run.status not in runs.FINAL
        if active and (run.status == "queued" or not run.session_id):
            return _error(409, "Wait for the run to finish, or stop it first.")
        if not run.session_id and not switches(run, choice[0]):
            return _error(409, NO_SESSION)
        if active:
            # an agent that asked its question can stay alive for minutes (a background command it left):
            # the reply stops that run, and the runner starts the reply only once it is over
            run = runs.request_stop(db, run.id)
        return follow_up(run, text.strip(), *choice)

    @app.post("/api/runs/{run_id}/compact")
    async def compact_run(run_id: str):
        run = find(run_id)
        if run is None:
            return _error(404, "no such run")
        if (stale := newer(run)) is not None:
            return stale
        if run.status not in runs.FINAL:
            return _error(409, "Wait for the run to finish, or stop it first.")
        if not run.session_id:
            return _error(409, NO_SESSION)
        if (run.backend or run.backend_choice) not in ("claude", "ollama") or run.session_id.startswith("ses_"):
            return _error(409, "Only a Claude conversation can be compacted.")
        change = projects.get_change(db, run.change_id) if run.change_id else None
        if change is not None and change.state != "open":
            return _error(409, f"This run's change was already {change.state}: the next message starts a fresh agent session, so there is nothing to compact.")
        return follow_up(run, runs.COMPACT_PROMPT)

    @app.post("/api/runs/{run_id}/resume")
    async def resume_run(run_id: str, request: Request):
        run = find(run_id)
        if run is None:
            return _error(404, "no such run")
        if (stale := newer(run)) is not None:
            return stale
        if run.status not in ("error", "cancelled"):
            return _error(409, "Only a run that failed or was stopped can be resumed.")
        body = await _body(request) or {}
        choice = picked(body)
        if isinstance(choice, JSONResponse):
            return choice
        if not run.session_id and not switches(run, choice[0]):
            return _error(409, NO_SESSION)
        extra = body.get("text") if isinstance(body.get("text"), str) else ""
        why = run.error or "it was stopped."
        prompt = (f"The previous attempt stopped: {why} Continue from where it stopped; "
                  "do not repeat finished steps.")
        return follow_up(run, prompt + (f"\n\n{extra.strip()}" if extra.strip() else ""), *choice)

    @app.post("/api/runs/{run_id}/restart")
    async def restart_run(run_id: str):
        run = find(run_id)
        if run is None:
            return _error(404, "no such run")
        if (stale := newer(run)) is not None:
            return stale
        if run.status not in runs.FINAL:
            return _error(409, "Wait for the run to finish, or stop it first.")
        if any(not Path(m.get("path", "")).is_file() for m in run.attachment_list()):
            return _error(409, uploads.GONE)
        old = projects.get_change(db, run.change_id) if run.change_id else None
        if old is not None:  # from scratch: a fresh change on the same project
            project = projects.get_project(db, old.project_id)
            if project is None:
                return _error(409, "This run's project no longer exists.")
            return project_run(project, old.in_place, prompt=run.prompt, skill=run.skill, mode=run.mode,
                               backend_choice=run.backend_choice, model_choice=run.model_choice,
                               parent_run_id=run.id, conversation_id=run.conversation_id,
                               attachments=run.attachment_list(), source=run.source)
        return queue(prompt=run.prompt, skill=run.skill, mode=run.mode, backend_choice=run.backend_choice,
                     model_choice=run.model_choice, workspace=run.workspace, parent_run_id=run.id,
                     conversation_id=run.conversation_id, attachments=run.attachment_list(), source=run.source)

    # -- projects and their changes ---------------------------------------------

    def project_error(exc: projects.ProjectError) -> JSONResponse:
        return _error(exc.status, str(exc))

    @app.get("/api/projects")
    def list_projects():
        return [projects.project_json(p) for p in projects.list_projects(db)]

    @app.post("/api/projects")
    async def create_project(request: Request):
        body = await _body(request)
        if body is None:
            return _error(400, "the body must be a JSON object")
        try:
            return JSONResponse(projects.project_json(projects.save_project(db, body)), status_code=201)
        except projects.ProjectError as exc:
            return project_error(exc)

    @app.put("/api/projects/{project_id}")
    async def update_project(project_id: str, request: Request):
        body = await _body(request)
        if body is None:
            return _error(400, "the body must be a JSON object")
        try:
            return projects.project_json(projects.save_project(db, body, project_id=project_id))
        except projects.ProjectError as exc:
            return project_error(exc)

    @app.delete("/api/projects/{project_id}")
    def delete_project(project_id: str):
        try:
            projects.delete_project(db, project_id)
        except projects.ProjectError as exc:
            return project_error(exc)
        return Response(status_code=204)

    def change_and_project(change_id: str):
        change = projects.get_change(db, change_id)
        project = projects.get_project(db, change.project_id) if change else None
        return (change, project) if change and project else (None, None)

    def change_busy(change_id: str) -> bool:
        marks = ",".join("?" * len(runs.ACTIVE))
        return db.execute(f"SELECT 1 FROM runs WHERE change_id = ? AND status IN ({marks}) LIMIT 1",
                          (change_id, *runs.ACTIVE)).fetchone() is not None

    async def on_own_connection(fn, change_id: str, *args):
        """Git can take a while: off the event loop, with a database connection of its own."""
        def work():
            own = open_db(cfg.db_path)
            try:
                change = projects.get_change(own, change_id)
                return fn(own, change, projects.get_project(own, change.project_id), *args)
            finally:
                own.close()
        return await asyncio.to_thread(work)

    @app.get("/api/changes/{change_id}")
    async def change_status(change_id: str):
        change, project = change_and_project(change_id)
        if change is None:
            return _error(404, "no such change")
        return await asyncio.to_thread(projects.status, change, project)

    @app.get("/api/changes/{change_id}/diff")
    async def change_diff(change_id: str, repo: str = "", run: str = ""):
        change, project = change_and_project(change_id)
        if change is None or repo not in change.repos:
            return _error(404, "no such change or repo")
        if run and run not in (change.repos[repo].get("turns") or {}):
            return _error(404, "that run changed nothing in this repo")
        at = next((r.path for r in project.repos if r.name == repo), "") if project else ""
        text, cut = await asyncio.to_thread(projects.diff, change, repo, run, at)
        return {"text": text, "cut": cut}

    @app.post("/api/changes/{change_id}/merge")
    async def change_merge(change_id: str, request: Request):
        change, _ = change_and_project(change_id)
        if change is None:
            return _error(404, "no such change")
        if change_busy(change_id):
            return _error(409, projects.BUSY)
        body = await _body(request) or {}
        try:
            merged = await on_own_connection(projects.merge_all, change_id, body.get("anyway") is True)
        except projects.ProjectError as exc:
            return project_error(exc)
        return {"merged": merged}

    @app.post("/api/changes/{change_id}/discard")
    async def change_discard(change_id: str):
        change, _ = change_and_project(change_id)
        if change is None:
            return _error(404, "no such change")
        if change_busy(change_id):
            return _error(409, projects.BUSY)
        try:
            await on_own_connection(projects.discard, change_id)
        except projects.ProjectError as exc:
            return project_error(exc)
        return {"state": "discarded"}

    # -- schedules -----------------------------------------------------------

    def schedule_json(schedule: schedules.Schedule) -> dict:
        last = runs.get_run(db, schedule.last_run_id) if schedule.last_run_id else None
        return {**schedule.as_dict(), "last_status": last.status if last else None}

    def clock() -> datetime:
        return datetime.now().astimezone()

    @app.get("/api/schedules")
    async def list_schedules():
        schedules.seed_chores(db, cfg, clock())  # the chores show before the runner first starts
        return {"schedules": [schedule_json(s) for s in schedules.list_schedules(db)]}

    @app.post("/api/schedules")
    async def add_schedule(request: Request):
        body = await _body(request)
        if body is None:
            return _error(400, "the body must be a JSON object")
        text = body.get("prompt") if isinstance(body.get("prompt"), str) else ""
        skill = body.get("skill") or None
        if skill is not None and skill not in skill_names(db):
            return _error(400, f"there is no skill called {skill!r}")
        if not text.strip() and not skill:
            return _error(400, "give a prompt or a skill")
        if len(text) > MAX_RUN_PROMPT_CHARS:
            return _error(400, f"prompt is longer than {MAX_RUN_PROMPT_CHARS} characters")
        cron = body.get("cron") if isinstance(body.get("cron"), str) and body["cron"].strip() else None
        run_at_text = body.get("run_at") if isinstance(body.get("run_at"), str) and body["run_at"].strip() else None
        if bool(cron) == bool(run_at_text):
            return _error(400, "give either a cron schedule or a date and time")
        run_at = None
        if run_at_text:
            try:
                run_at = datetime.fromisoformat(run_at_text).astimezone()
            except ValueError:
                return _error(400, "run_at must be a date and time like 2026-11-20T09:00")
            if run_at <= clock():
                return _error(400, "that date and time is in the past")
        if cron:
            try:
                schedules.trigger(cron.strip())
            except ValueError as exc:
                return _error(400, f"cron: {exc}")
        backend = body.get("backend") or "auto"
        if backend not in CHOICES:
            return _error(400, "backend must be " + ", ".join(CHOICES[:-1]) + " or " + CHOICES[-1])
        try:
            check_pin(cfg, backend)
        except RunRefused as exc:
            return _error(400, str(exc))
        model = body.get("model") or None
        if model is not None and not (isinstance(model, str) and valid_model(model)):
            return _error(400, "that model name is not allowed")
        prompt = text.strip() or f"Run scheduled routine: {skill}"
        label = body.get("label") if isinstance(body.get("label"), str) and body["label"].strip() else None
        created = schedules.add_schedule(
            db, label=(label or skill or prompt)[:80].strip(), prompt=prompt, skill=skill,
            cron=cron.strip() if cron else None, run_at=run_at, backend=backend, model=model, now=clock())
        return JSONResponse(schedule_json(created), status_code=201)

    @app.post("/api/schedules/{schedule_id}/run")
    async def run_schedule(schedule_id: str):
        if schedules.get_schedule(db, schedule_id) is None:
            return _error(404, "no such schedule")
        if not runs.runner_alive(db):
            return _error(409, runs.RUNNER_DOWN)
        return JSONResponse(run_json(schedules.run_now(db, schedule_id, clock())), status_code=201)  # type: ignore[arg-type]

    @app.post("/api/schedules/{schedule_id}/{action}")
    async def toggle_schedule(schedule_id: str, action: str):
        if action not in ("pause", "resume"):
            return _error(404, "unknown action")
        changed = schedules.set_enabled(db, schedule_id, action == "resume", clock())
        return schedule_json(changed) if changed else _error(404, "no such schedule")

    @app.delete("/api/schedules/{schedule_id}")
    async def delete_schedule(schedule_id: str):
        schedule = schedules.get_schedule(db, schedule_id)
        if schedule is None:
            return _error(404, "no such schedule")
        if not schedules.delete_schedule(db, schedule_id):
            return _error(400, "the built-in chores cannot be deleted; pause them instead")
        return Response(status_code=204)

    @app.get("/api/runner")
    async def runner_info():
        beat = runs.read_heartbeat(db)
        info = (beat or {}).get("info", {})
        return {
            "alive": runs.runner_alive(db),
            "age_s": beat["age_s"] if beat else None,
            "slots_in_use": beat["slots_in_use"] if beat else 0,
            "max_parallel": info.get("max_parallel", cfg.runs_max_parallel),
            "backends": info.get("backends", {}),
            "models": info.get("models", {}),
            "pin": cfg.runs_pin,
            "draining": info.get("draining", False),
            "default_backend": cfg.runs_pin or "auto",
        }

    @app.get("/api/overview")
    async def overview_numbers():
        return await asyncio.to_thread(overview.overview, cfg, open_db(cfg.db_path))

    @app.get("/api/overview/usage")
    async def overview_usage():
        def compute() -> dict:
            now = time.time()
            numbers = overview.overview(cfg, open_db(cfg.db_path))
            records = usage.load_usage(cfg.claude_projects, now - 30 * 86400)
            return usage.summarize(records, now, numbers["session_sources"])

        return await asyncio.to_thread(compute)

    @app.get("/api/drill/connections")
    async def drill_connections():
        return outbound.connections()

    @app.api_route("/api/{rest:path}", methods=["GET", "POST"])
    async def api_not_found(rest: str):
        return _error(404, "no such API route")

    @app.get("/{path:path}")
    async def ui(path: str):
        dist = cfg.ui_dist.resolve()
        index_html = dist / "index.html"
        if not index_html.is_file():
            return PlainTextResponse("UI not built: run npm --prefix ui run build",
                                     status_code=503)
        candidate = (dist / path).resolve()
        # only files that really live under ui/dist are ever sent
        if path and candidate.is_file() and candidate.is_relative_to(dist):
            return FileResponse(candidate)
        return FileResponse(index_html, headers={"Cache-Control": "no-cache"})

    return app


def app_from_config() -> FastAPI:
    """Factory for `uvicorn --factory` (scripts/dev.sh)."""
    from .config import load_config

    return create_app(load_config(), jev=True)
