import asyncio
import json
import time
from dataclasses import replace

import httpx
import pytest

from nova import connections, home, schedules
from nova.net import Outbound
from nova.store import open_db

from test_home import FakeHA


class FakeMachine:
    def __init__(self):
        self.auth = {"loggedIn": True, "authMethod": "claude.ai", "loginExpiresAt": "2027-01-01T00:00:00Z",
                     "email": "someone@example.com", "orgId": "org-1"}
        self.opencode = (0, "1.19.5\n")
        self.cursor = (0, "2026.11.30-abc\n")
        self.codex = (0, "codex-cli 0.58.0\n")
        self.installed = {"ollama", "claude", "opencode", "cursor-agent", "codex"}
        self.claude_installed = True
        self.mcp = {"memory": ["memory_search", "memory_store"], "nova": ["home_control", "skill_patch"],
                    "graft": ["graft_ask", "graft_grep", "graft_map"]}
        self.runner_unit = (3, "inactive\n")
        self.calls = []
        self.clock = 1_800_000_000.0

    def run(self, argv, timeout):
        self.calls.append(("run", argv[1] if len(argv) > 1 else argv[0]))
        if argv[1:] == ["auth", "status"]:
            if not self.claude_installed:
                return 127, ""
            return 0, json.dumps(self.auth)
        if argv[1:] == ["--version"]:
            return {"cursor-agent": self.cursor, "codex": self.codex}.get(argv[0], self.opencode)
        if argv[1:] == ["--user", "is-active", "nova-runner"]:
            return self.runner_unit
        return 127, ""

    def which(self, program):
        return program in self.installed

    def mcp_tools(self, name, spec):
        self.calls.append(("mcp", name))
        found = self.mcp.get(name)
        if isinstance(found, Exception):
            raise found
        return found

    def now(self):
        return self.clock


@pytest.fixture
def setup(cfg, tmp_path):
    ha = FakeHA()
    state = {"ollama": True, "llamacpp": True, "headroom": True, "tuya": {"success": True, "result": {"access_token": "T", "expire_time": 7200}},
             "tuya_calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        host, port, path = request.url.host, request.url.port, request.url.path
        if port == 11434:
            if not state["ollama"]:
                raise httpx.ConnectError("refused")
            return httpx.Response(200, json={"models": [{"name": "qwen3.5:9b", "size_vram": 6_000_000_000}]})
        if port == 8092:
            if not state["llamacpp"]:
                raise httpx.ConnectError("refused")
            return httpx.Response(200, json={"data": [{"id": "qwen4"}]})
        if port == 8787:
            if not state["headroom"]:
                raise httpx.ConnectError("refused")
            return httpx.Response(200, json={"service": "headroom-proxy", "status": "healthy", "ready": True})
        if host.startswith("openapi.tuya"):
            state["tuya_calls"] += 1
            return httpx.Response(200, json=state["tuya"])
        return ha(request)

    dash = tmp_path / "dash"
    dash.mkdir()
    cfg = replace(cfg, cursor_bin="cursor-agent", codex_bin="codex", runs_opencode_bin="opencode",
                  ollama_url="http://127.0.0.1:11434", env_file=dash / "tools.env",
                  connections_headroom_url="http://127.0.0.1:8787/health")
    cfg.token_path.write_text("t0ken")
    home.write_config(cfg, home.HomeConfig("http://127.0.0.1:8123", "good-token"))
    cfg.tuya_config_file.write_text(json.dumps({"access_id": "i", "access_secret": "s"}))
    jev = dash / "jev"
    jev.mkdir()
    (jev / "gate.jsonl").write_text(json.dumps({"ts": "2027-01-15T07:55:00", "called": True, "latency_ms": 209}) + "\n")
    (jev / "turn.jsonl").write_text(json.dumps({"ts": "2027-01-15T07:50:00", "called": True, "latency_ms": 245}) + "\n")
    (dash / "tools.env").write_text("TYPESAFE_API_KEY=secret-key\n")
    claude_json = tmp_path / "claude.json"
    claude_json.write_text(json.dumps({"mcpServers": {
        "memory": {"type": "stdio", "command": "python3", "args": ["memory-proxy.py"],
                   "env": {"MEMORY_URL": "http://127.0.0.1:4700/api/memory/mcp"}},
        "nova": {"type": "stdio", "command": "python3", "args": ["bin/nova-mcp.py"]},
        "graft": {"type": "stdio", "command": "graft", "args": ["mcp"]}}}))
    opencode_json = tmp_path / "opencode.json"
    opencode_json.write_text(json.dumps({"mcp": {"memory": {}, "nova": {}}}))
    db = open_db(cfg.db_path)
    machine = FakeMachine()
    stale = {"value": False}
    checker = connections.Connections(
        cfg, db, Outbound(httpx.MockTransport(handler)), machine=machine, index_stale=lambda: stale["value"],
        claude_json=claude_json, opencode_json=opencode_json, jev_dir=jev, version="0.1.0")
    return {"checker": checker, "machine": machine, "state": state, "ha": ha, "cfg": cfg, "db": db, "stale": stale}


def by_id(result):
    return {c["id"]: c for c in result["connections"]}


def heartbeat(db, age_s, slots=0):
    db.execute("INSERT OR REPLACE INTO runner_heartbeat(id, pid, at, slots_in_use, info) VALUES (1, 1, ?, ?, ?)",
               (time.time() - age_s, slots, json.dumps({"max_parallel": 2})))
    db.commit()


async def test_everything_healthy(setup):
    heartbeat(setup["db"], 5, slots=1)
    found = by_id(await setup["checker"].check())
    states = {k: v["state"] for k, v in found.items()}
    assert states == {
        "ollama": "ok", "claude": "ok", "opencode": "ok", "cursor": "ok", "codex": "ok", "nova": "ok", "runner": "ok",
        "headroom": "ok", "home-assistant": "ok", "tuya": "ok",
        "vault": "ok", "jev": "ok",
        "mcp:memory": "ok", "mcp:nova": "ok", "mcp:graft": "ok"}
    assert "qwen3.5:9b" in found["ollama"]["detail"]
    assert "1 of 2" in found["runner"]["detail"]
    assert "2 tools" in found["mcp:memory"]["detail"] and "NOVA" in found["mcp:memory"]["detail"]
    assert "opencode" in found["mcp:memory"]["detail"]
    assert "NOVA's tools" in found["mcp:nova"]["detail"]
    assert found["mcp:graft"]["detail"] == "3 tools; its own server; not in opencode"
    assert {c["group"] for c in found.values()} == {"Brains", "Services", "Integrations", "Agent tools"}
    assert all(isinstance(c["ms"], int) for c in found.values())


async def test_no_secret_or_personal_detail_is_shown(setup):
    heartbeat(setup["db"], 5)
    text = json.dumps(await setup["checker"].check())
    for secret in ("someone@example.com", "org-1", "secret-key", "good-token", "t0ken", '"s"'):
        assert secret not in text


async def test_claude_states(setup):
    machine, checker = setup["machine"], setup["checker"]
    machine.auth = {**machine.auth, "loggedIn": False}
    assert by_id(await checker.check(fresh=True))["claude"]["state"] == "down"
    machine.auth = {**machine.auth, "loggedIn": True}
    setup["cfg"].token_path.parent.joinpath("claude-limit-until").write_text(str(int(time.time()) + 3600))
    claude = by_id(await checker.check(fresh=True))["claude"]
    assert claude["state"] == "warn" and "usage limit until" in claude["detail"]
    setup["cfg"].token_path.parent.joinpath("claude-limit-until").write_text(str(int(time.time()) - 60))
    assert by_id(await checker.check(fresh=True))["claude"]["state"] == "ok"  # an old limit has reset


async def test_failures_are_named(setup):
    s = setup
    s["state"]["ollama"] = False
    s["state"]["headroom"] = False
    s["machine"].opencode = (1, "")
    s["machine"].mcp["graft"] = RuntimeError("no answer from the server")
    s["ha"].down = True
    s["state"]["tuya"] = {"success": False, "code": 28841101, "msg": "No permissions. Your subscription to cloud development plan has expired."}
    heartbeat(s["db"], 500)
    found = by_id(await s["checker"].check(fresh=True))
    assert found["ollama"]["state"] == "down"
    assert found["headroom"]["state"] == "warn" and "straight to Anthropic" in found["headroom"]["detail"]
    assert found["opencode"]["state"] == "down"
    assert found["mcp:graft"]["state"] == "down" and "no answer" in found["mcp:graft"]["detail"]
    assert found["home-assistant"]["state"] == "down" and "unreachable" in found["home-assistant"]["detail"]
    assert found["tuya"]["state"] == "down" and "expired" in found["tuya"]["detail"]
    assert found["runner"]["state"] == "down" and "500 s ago" in found["runner"]["detail"]


async def test_only_the_agents_that_are_installed_are_listed(setup):
    s = setup
    heartbeat(s["db"], 5)
    s["state"]["ollama"] = False
    s["machine"].installed = {"opencode", "cursor-agent"}  # a machine's own choice: no Claude, no Codex
    found = by_id(await s["checker"].check(fresh=True))
    assert {"opencode", "cursor"} <= set(found) and not {"claude", "codex", "agents"} & set(found)
    s["machine"].installed = {"claude"}
    found = by_id(await s["checker"].check(fresh=True))
    assert "claude" in found and not {"opencode", "cursor", "codex", "agents"} & set(found)
    s["machine"].installed = {"ollama"}  # installed but not answering: down, with the way to start it
    found = by_id(await s["checker"].check(fresh=True))
    assert found["ollama"]["state"] == "down" and "systemctl start ollama" in found["ollama"]["detail"]


async def test_no_agent_at_all_is_one_off_row_with_the_way_to_install(setup):
    s = setup
    heartbeat(s["db"], 5)
    s["machine"].installed = {"ollama"}
    found = by_id(await s["checker"].check(fresh=True))
    assert not {"claude", "opencode", "cursor", "codex"} & set(found)
    row = found["agents"]
    assert (row["group"], row["name"], row["state"]) == ("Brains", "Coding agents", "off")
    assert row["detail"] == "none installed: scripts/install.sh --agents opencode (or claude, cursor, codex)"


async def test_a_named_but_missing_program_is_listed_as_down(setup):
    s = setup
    heartbeat(s["db"], 5)
    s["machine"].installed = {"ollama"}
    s["machine"].claude_installed = False
    s["machine"].opencode = (127, "")
    s["checker"].cfg = replace(s["cfg"], claude_bin="/opt/claude", runs_opencode_bin="/opt/oc", runs_opencode_explicit=True)
    found = by_id(await s["checker"].check(fresh=True))
    assert found["claude"]["state"] == "down" and "configured at /opt/claude but not found" in found["claude"]["detail"]
    assert found["opencode"]["state"] == "down" and "configured at /opt/oc but not found" in found["opencode"]["detail"]
    assert "agents" not in found and "codex" not in found


async def test_ollama_is_off_only_when_it_would_run_here(setup):
    s = setup
    s["state"]["ollama"] = False
    s["machine"].installed = set()
    s["checker"].cfg = replace(s["cfg"], ollama_url="http://192.0.2.50:11434")
    assert by_id(await s["checker"].check(fresh=True))["ollama"]["state"] == "down"  # elsewhere: down, not "not installed"


async def test_llamacpp_is_listed_only_when_configured_and_says_what_it_serves(setup):
    s = setup
    assert "llamacpp" not in by_id(await s["checker"].check(fresh=True))
    s["checker"].cfg = replace(s["cfg"], llamacpp_url="http://127.0.0.1:8092")
    found = by_id(await s["checker"].check(fresh=True))
    assert found["llamacpp"]["state"] == "ok" and found["llamacpp"]["detail"] == "answering; serves qwen4"
    assert found["llamacpp"]["group"] == "Brains" and found["llamacpp"]["name"] == "llama.cpp server"
    s["state"]["llamacpp"] = False
    found = by_id(await s["checker"].check(fresh=True))
    assert found["llamacpp"]["state"] == "down"
    assert found["llamacpp"]["detail"] == (
        "not answering at http://127.0.0.1:8092 (ConnectError): systemctl --user start nova-llamacpp")
    s["checker"].cfg = replace(s["cfg"], llamacpp_url="http://192.0.2.50:8092")
    assert "systemctl" not in by_id(await s["checker"].check(fresh=True))["llamacpp"]["detail"]


async def test_headroom_is_listed_only_when_configured(setup):
    s = setup
    heartbeat(s["db"], 5)
    assert "headroom" in by_id(await s["checker"].check(fresh=True))
    s["checker"].cfg = replace(s["cfg"], connections_headroom_url=None)
    s["state"]["headroom"] = False
    found = by_id(await s["checker"].check(fresh=True))
    assert "headroom" not in found and len(found) == 14


async def test_off_on_purpose_and_not_set_up(setup):
    s = setup
    heartbeat(s["db"], 5)
    home.write_config(s["cfg"], None)
    s["cfg"].tuya_config_file.unlink()
    found = by_id(await s["checker"].check(fresh=True))
    assert found["home-assistant"]["state"] == "off" and found["tuya"]["state"] == "off"


async def test_jev(setup):
    heartbeat(setup["db"], 5)
    jev = by_id(await setup["checker"].check())["jev"]
    assert "209 ms" in jev["detail"]  # the newest decision, from the gate
    (setup["checker"].jev_dirs[0] / "gate.jsonl").write_text(
        json.dumps({"ts": "2027-01-15T08:00:00", "called": True, "error": "URLError"}) + "\n")
    jev = by_id(await setup["checker"].check(fresh=True))["jev"]
    assert jev["state"] == "down" and "URLError" in jev["detail"]


async def test_vault_index(setup):
    # without a way to refresh, a stale index needs a look
    heartbeat(setup["db"], 5)
    setup["stale"]["value"] = True
    vault = by_id(await setup["checker"].check())["vault"]
    assert vault["state"] == "warn" and "behind" in vault["detail"]


async def test_vault_index_refreshes_itself(setup):
    # agents write notes and facts all day: a stale index is normal, so the check brings it up to date
    checker, stale = setup["checker"], setup["stale"]
    calls = []

    def refresh():
        calls.append(1)
        stale["value"] = False
        return {"nodes": 645}

    checker.refresh_index = refresh
    heartbeat(setup["db"], 5)
    stale["value"] = True
    vault = by_id(await checker.check(fresh=True))["vault"]
    assert calls == [1]
    assert (vault["state"], vault["detail"]) == ("ok", "readable; NOVA's index was behind the notes and is up to date now")


async def test_vault_index_refresh_failure_needs_a_look(setup):
    checker = setup["checker"]

    def refresh():
        raise OSError("disk full")

    checker.refresh_index = refresh
    heartbeat(setup["db"], 5)
    setup["stale"]["value"] = True
    vault = by_id(await checker.check(fresh=True))["vault"]
    assert (vault["state"], vault["detail"]) == ("warn", "readable, but NOVA could not refresh its index: disk full")


async def test_results_are_reused_until_they_age(setup):
    heartbeat(setup["db"], 5)
    checker, machine, state = setup["checker"], setup["machine"], setup["state"]
    await checker.check()
    calls, tuya = len(machine.calls), state["tuya_calls"]
    await checker.check()
    assert len(machine.calls) == calls and state["tuya_calls"] == tuya  # all cached
    machine.clock += 31  # quick checks are older than 30 s; MCP (60 s) and Tuya (10 min) are not
    await checker.check()
    assert not any(c[0] == "mcp" for c in machine.calls[calls:]) and state["tuya_calls"] == tuya
    machine.clock += 600
    await checker.check()
    assert state["tuya_calls"] == tuya + 1
    before = len(machine.calls)
    await checker.check(fresh=True)
    assert any(c[0] == "mcp" for c in machine.calls[before:])


async def test_a_probe_that_hangs_or_breaks_does_not_stop_the_rest(setup):
    heartbeat(setup["db"], 5)
    checker = setup["checker"]

    async def hangs():
        await asyncio.sleep(5)

    async def breaks():
        raise ValueError("bad answer")

    checker.extra = [("slow", "Services", "Slow thing", 30, hangs, 0.05),
                     ("broken", "Services", "Broken thing", 30, breaks, 1)]
    found = by_id(await checker.check(fresh=True))
    assert found["slow"]["state"] == "down" and "no answer within" in found["slow"]["detail"]
    assert found["broken"]["state"] == "down" and "bad answer" in found["broken"]["detail"]
    assert found["ollama"]["state"] == "ok"


def test_api(setup, cfg):
    from fastapi.testclient import TestClient

    from nova.api import create_app
    from test_api import ApiShelf
    from test_chat import FakeBrain

    app = create_app(cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound())
    app.state.connections = setup["checker"]
    heartbeat(setup["db"], 5)
    with TestClient(app, base_url="http://127.0.0.1:4700") as client:
        found = client.get("/api/connections").json()
        assert found["checked_at"] and len(found["connections"]) == 15
        assert client.get("/api/connections", params={"fresh": "1"}).status_code == 200


async def test_cursor_and_codex_down_when_configured_but_missing_or_broken(setup):
    s = setup
    heartbeat(s["db"], 5)
    s["machine"].cursor = (127, "")
    s["machine"].codex = (1, "")
    s["checker"].cfg = replace(s["cfg"], cursor_bin="cursor-agent", cursor_explicit=True)
    found = by_id(await s["checker"].check(fresh=True))
    assert found["cursor"]["state"] == "down" and "configured at cursor-agent but not found" in found["cursor"]["detail"]
    assert found["codex"]["state"] == "down" and "does not answer --version" in found["codex"]["detail"]


async def test_a_runner_that_has_not_beaten_yet_is_starting_when_systemd_says_active(setup):
    s = setup
    s["machine"].runner_unit = (0, "active\n")
    found = by_id(await s["checker"].check(fresh=True))["runner"]
    assert found["state"] == "warn" and found["detail"].startswith("starting:")
    s["machine"].runner_unit = (3, "inactive\n")
    found = by_id(await s["checker"].check(fresh=True))["runner"]
    assert found["state"] == "down" and "systemctl --user start nova-runner" in found["detail"]


async def test_a_runner_that_is_not_ok_is_not_reused_from_the_cache(setup):
    s = setup
    s["machine"].runner_unit = (0, "active\n")
    assert by_id(await s["checker"].check())["runner"]["state"] == "warn"
    heartbeat(s["db"], 1)
    assert by_id(await s["checker"].check())["runner"]["state"] == "ok"  # no fresh=True: it was asked again
    assert by_id(await s["checker"].check())["runner"]["state"] == "ok"
    s["db"].execute("DELETE FROM runner_heartbeat")
    s["db"].commit()
    assert by_id(await s["checker"].check())["runner"]["state"] == "ok"  # ok is still reused for QUICK_S
    assert {c["id"]: c["state"] for c in s["checker"].latest()}["runner"] == "ok"
