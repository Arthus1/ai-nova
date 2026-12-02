"""`nova agents`: NOVA's hooks replace another tool's hook entries, everything else stays, and every change is backed up."""
import json
from pathlib import Path

import pytest

from nova import agentsetup

OLD = "/opt/old-tool/scripts/hooks/old_hooks.py"


@pytest.fixture
def machine(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    paths = agentsetup.Paths(claude_settings=home / ".claude" / "settings.json",
                             opencode_plugins=home / ".config" / "opencode" / "plugins",
                             bin_dir=home / ".local" / "bin", nova_toml=home / ".config" / "nova" / "nova.toml",
                             backups=tmp_path / "data" / "backups")
    settings = {"model": "haiku", "hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": f"python3 {OLD} session-start", "timeout": 15}]},
                         {"matcher": "^startup$", "hooks": [{"type": "command", "command": "bash other.sh"}]}],
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": f"python3 {OLD} pre-bash"}]},
                       {"matcher": "Bash", "hooks": [{"type": "command", "command": "node graft.cjs pre-bash"}]}],
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": f"python3 {OLD} prompt-submit"}]}],
        "Stop": [{"hooks": [{"type": "command", "command": "node graft.cjs stop"}]}]}}
    paths.claude_settings.parent.mkdir(parents=True)
    paths.claude_settings.write_text(json.dumps(settings, indent=2))
    paths.opencode_plugins.mkdir(parents=True)
    (paths.opencode_plugins / "old.ts").write_text(f'const HOOKS = "{OLD}"\n')
    (paths.opencode_plugins / "unrelated.ts").write_text("export const X = 1\n")
    (paths.opencode_plugins / "nova.ts").write_text(f'const HOOKS = "{OLD}"  // opencode 1 plugin\n')
    paths.bin_dir.mkdir(parents=True)
    (tmp_path / "old-jevq.py").write_text("old\n")
    (paths.bin_dir / "jevq").symlink_to(tmp_path / "old-jevq.py")
    paths.nova_toml.parent.mkdir(parents=True)
    paths.nova_toml.write_text('[vault]\ndir = "~/v"\n\n[runs]\nlocal_agent = "/opt/old-tool/agent.py"\nmax_parallel = 2\n')
    return paths


def commands(paths):
    settings = json.loads(paths.claude_settings.read_text())
    return {event: [h["command"] for g in groups for h in g["hooks"]] for event, groups in settings["hooks"].items()}


def test_status_sees_another_tools_wiring(machine):
    found = agentsetup.status(machine)
    assert {name: info["state"] for name, info in found.items()} == {
        "claude-code": "other", "opencode": "other", "jevq": "other", "local-agent": "other", "mcp": "none"}


def test_install_replaces_only_the_hook_entries_and_backs_everything_up(machine):
    before = machine.claude_settings.read_text()
    folder = agentsetup.apply(machine, list(agentsetup.TARGETS))
    got = commands(machine)
    mine = agentsetup.hook_command(machine, "pre-bash")
    assert got["PreToolUse"][0] == mine and "node graft.cjs pre-bash" in got["PreToolUse"]
    assert got["SessionStart"] == [agentsetup.hook_command(machine, "session-start"), "bash other.sh"]
    assert got["Stop"] == ["node graft.cjs stop"] and json.loads(machine.claude_settings.read_text())["model"] == "haiku"
    assert not any(OLD in c for cs in got.values() for c in cs)
    assert sum(len(cs) for cs in got.values()) == len(agentsetup.HOOKS) + 3   # NOVA's 7 + the 3 other hooks
    assert (folder / ".claude" / "settings.json").read_text() == before
    # opencode 2: NOVA's plugin folder with the hooks' real path; the old ones (another tool's and NOVA's
    # opencode 1 file) moved into the backup, the unrelated one kept
    plugin = (machine.opencode_plugins / "nova" / "index.ts").read_text()
    assert str(machine.agents / "nova_hooks.py") in plugin and "__NOVA_HOOKS__" not in plugin
    assert not (machine.opencode_plugins / "old.ts").exists() and (folder / ".config/opencode/plugins/old.ts").exists()
    assert not (machine.opencode_plugins / "nova.ts").exists() and (folder / ".config/opencode/plugins/nova.ts").exists()
    assert (machine.opencode_plugins / "unrelated.ts").exists()
    # links and the local agent
    assert Path((machine.bin_dir / "jevq").resolve()) == (machine.agents / "jevq.py").resolve()
    assert (folder / ".local/bin/jevq.link").read_text().strip().endswith("old-jevq.py")
    toml = machine.nova_toml.read_text()
    assert f'local_agent = "{machine.agents / "local_memory_agent.py"}"' in toml and "max_parallel = 2" in toml
    assert {n: i["state"] for n, i in agentsetup.status(machine).items() if n != "mcp"} == dict.fromkeys(
        ("claude-code", "opencode", "jevq", "local-agent"), "nova")   # no agent installed here: mcp is none


def test_install_twice_changes_nothing_more(machine):
    agentsetup.apply(machine, list(agentsetup.TARGETS))
    once = (machine.claude_settings.read_text(), machine.nova_toml.read_text())
    agentsetup.apply(machine, list(agentsetup.TARGETS))
    assert (machine.claude_settings.read_text(), machine.nova_toml.read_text()) == once


def test_uninstall_removes_novas_entries_only(machine):
    agentsetup.apply(machine, list(agentsetup.TARGETS))
    agentsetup.apply(machine, list(agentsetup.TARGETS), remove=True)
    got = commands(machine)
    assert got == {"SessionStart": ["bash other.sh"], "PreToolUse": ["node graft.cjs pre-bash"], "Stop": ["node graft.cjs stop"]}
    assert not (machine.opencode_plugins / "nova").exists() and not (machine.bin_dir / "jevq").exists()
    assert "local_agent" not in machine.nova_toml.read_text()


def test_one_target_at_a_time(machine):
    agentsetup.apply(machine, ["local-agent"])
    assert agentsetup.status(machine)["local-agent"]["state"] == "nova"
    assert agentsetup.status(machine)["claude-code"]["state"] == "other"


def test_the_plugin_template_and_the_hooks_exist():
    template = (agentsetup.AGENTS / "opencode" / "nova.ts").read_text()
    assert "__NOVA_HOOKS__" in template
    # opencode 2 shape: a default export with an id and setup, hooks registered through the context
    assert "export default {" in template and 'id: "nova"' in template and "async setup(ctx" in template
    for hook in ('ctx.session.hook("prompt"', 'ctx.session.hook("context"', 'ctx.tool.hook("execute.before"'):
        assert hook in template, hook
    # an automation's shell command or script runs later with no hook, so it is checked when created
    assert "automation[._-]create" in template and 'action.type === "shell"' in template
    for name in ("nova_hooks.py", "jevq.py", "local_memory_agent.py", "opencode/oc-continue.py"):
        assert (agentsetup.AGENTS / name).is_file(), name


# -- MCP server `nova` -----------------------------------------------------------------------

SERVER = Path("/opt/nova/bin/nova-mcp.py")


@pytest.fixture
def agents(machine, tmp_path):
    """Four installed agents: Claude Code with other servers, opencode with nothing yet, Cursor with someone
    else's `nova`, Codex with a config of its own."""
    home = tmp_path / "home"
    claude, opencode = home / ".claude.json", home / ".config" / "opencode" / "opencode.json"
    cursor, codex = home / ".cursor" / "mcp.json", home / ".codex" / "config.toml"
    claude.write_text(json.dumps({"numStartups": 3, "mcpServers": {"github": {"command": "gh-mcp"}}}))
    opencode.parent.mkdir(parents=True, exist_ok=True)
    opencode.write_text(json.dumps({"model": "x/y", "instructions": ["a.md"]}))
    cursor.parent.mkdir(parents=True)
    cursor.write_text(json.dumps({"mcpServers": {"nova": {"command": "node", "args": ["/elsewhere/nova.js"]}}}))
    codex.parent.mkdir(parents=True)
    codex.write_text('model = "o4"\n\n[mcp_servers.other]\ncommand = "other"\n')
    from dataclasses import replace
    return replace(machine, mcp_server=SERVER, mcp_configs=(
        ("claude", claude), ("opencode", opencode), ("cursor", cursor), ("codex", codex)))


def test_mcp_install_adds_nova_and_keeps_everything_else(agents):
    before_cursor = dict(agents.mcp_configs)["cursor"].read_text()
    folder = agentsetup.apply(agents, ["mcp"])
    files = dict(agents.mcp_configs)
    claude = json.loads(files["claude"].read_text())
    assert claude["numStartups"] == 3 and claude["mcpServers"]["github"] == {"command": "gh-mcp"}
    assert claude["mcpServers"]["nova"] == {"type": "stdio", "command": "python3", "args": [str(SERVER)], "env": {}}
    opencode = json.loads(files["opencode"].read_text())
    assert opencode["model"] == "x/y" and opencode["mcp"]["nova"]["command"] == ["python3", str(SERVER)]
    assert files["cursor"].read_text() == before_cursor  # someone else's `nova`: left alone
    codex = files["codex"].read_text()
    assert codex.startswith('model = "o4"\n\n[mcp_servers.other]\ncommand = "other"\n')
    assert f'[mcp_servers.nova]\ncommand = "python3"\nargs = ["{SERVER}"]\n' in codex
    assert (folder / ".claude.json").is_file() and (folder / ".codex" / "config.toml").is_file()
    assert not (folder / ".cursor").exists()  # nothing changed there, nothing backed up
    assert {a: agentsetup.mcp_state(agents, a, p) for a, p in agents.mcp_configs} == {
        "claude": "nova", "opencode": "nova", "cursor": "other", "codex": "nova"}
    assert agentsetup.status(agents)["mcp"]["state"] == "other"


def test_mcp_install_twice_changes_nothing_and_uninstall_removes_only_nova(agents):
    agentsetup.apply(agents, ["mcp"])
    files = dict(agents.mcp_configs)
    after = {a: p.read_text() for a, p in files.items()}
    assert any("already there" in line for line in agentsetup.plan(agents, ["mcp"]))
    agentsetup.apply(agents, ["mcp"])
    assert {a: p.read_text() for a, p in files.items()} == after
    agentsetup.apply(agents, ["mcp"], remove=True)
    assert json.loads(files["claude"].read_text())["mcpServers"] == {"github": {"command": "gh-mcp"}}
    assert json.loads(files["opencode"].read_text())["mcp"] == {}
    assert json.loads(files["cursor"].read_text())["mcpServers"]["nova"]["command"] == "node"  # not ours: kept
    assert files["codex"].read_text().rstrip("\n") == 'model = "o4"\n\n[mcp_servers.other]\ncommand = "other"'


def test_mcp_leaves_a_file_it_cannot_read_alone(agents):
    opencode = dict(agents.mcp_configs)["opencode"]
    opencode.write_text('{\n  // my comment\n  "model": "x/y"\n}\n')
    before = opencode.read_text()
    assert any("could not read it" in line for line in agentsetup.plan(agents, ["mcp"]))
    agentsetup.apply(agents, ["mcp"])
    assert opencode.read_text() == before


def test_mcp_creates_the_config_of_an_installed_agent_that_has_none(agents, tmp_path):
    from dataclasses import replace
    fresh = tmp_path / "home" / ".config" / "opencode" / "new" / "opencode.json"
    paths = replace(agents, mcp_configs=(("opencode", fresh),))
    agentsetup.apply(paths, ["mcp"])
    assert json.loads(fresh.read_text()) == {"mcp": {"nova": agentsetup.mcp_entry(paths, "opencode")}}


def test_mcp_with_no_agent_installed_does_nothing(machine):
    assert agentsetup.plan(machine, ["mcp"]) == [
        "MCP server nova: no agent found (Claude Code, opencode, Cursor, Codex); nothing to do"]
    assert agentsetup.status(machine)["mcp"] == {"state": "none", "detail": []}


def test_preflight_mcp_check():
    from nova.preflight import agents_mcp_check
    assert agents_mcp_check({}).status == "off"
    assert agents_mcp_check({"claude": "nova", "opencode": "nova"}).status == "pass"
    warn = agents_mcp_check({"claude": "nova", "opencode": "none", "cursor": "other"})
    assert warn.status == "warn" and "opencode" in warn.detail and "cursor" in warn.detail
    assert "uv run nova agents install mcp" in warn.detail


def test_default_paths_list_only_installed_agents(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".cursor").mkdir(parents=True)
    (home / ".cursor" / "mcp.json").write_text("{}")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(agentsetup.shutil, "which", lambda name: None)
    from nova.config import Config
    cfg = Config(vault_dir=tmp_path / "v", data_dir=tmp_path / "d")
    assert agentsetup.Paths.default(cfg).mcp_configs == (("cursor", home / ".cursor" / "mcp.json"),)


@pytest.mark.parametrize("table", [
    '[mcp_servers.nova] # mine\ncommand = "node"\n',
    '[ mcp_servers.nova ]\ncommand = "node"\n',
    '[mcp_servers."nova"]\ncommand = "node"\n',
    '[mcp_servers]\nnova = { command = "node" }\n',
    'mcp_servers.nova.command = "node"\n',
    '[mcp_servers.nova]\ncommand = "node"',
])
def test_codex_sees_every_spelling_of_someone_elses_nova(agents, table):
    codex = dict(agents.mcp_configs)["codex"]
    codex.write_text(table)
    assert agentsetup.mcp_state(agents, "codex", codex) == "other"
    agentsetup.apply(agents, ["mcp"])
    assert codex.read_text() == table


def test_codex_uninstall_takes_nova_subtables_and_keeps_the_rest(agents):
    codex = dict(agents.mcp_configs)["codex"]
    agentsetup.apply(agents, ["mcp"])
    codex.write_text(codex.read_text() + '\n[mcp_servers.nova.env]\nX = "1"\n\n[profiles.fast]\nmodel = "m"\n')
    agentsetup.apply(agents, ["mcp"], remove=True)
    import tomllib
    data = tomllib.loads(codex.read_text())
    assert data == {"model": "o4", "mcp_servers": {"other": {"command": "other"}}, "profiles": {"fast": {"model": "m"}}}


def test_codex_inline_servers_table_is_left_alone(agents):
    codex = dict(agents.mcp_configs)["codex"]
    codex.write_text('mcp_servers = { other = { command = "x" } }\n')
    before = codex.read_text()
    agentsetup.apply(agents, ["mcp"])
    assert codex.read_text() == before  # appending a table would break the file


@pytest.mark.parametrize("text", ['{"mcpServers": null}', '[1, 2]', '{"mcpServers": []}'])
def test_json_of_an_unexpected_shape_is_unreadable_and_untouched(agents, text):
    claude = dict(agents.mcp_configs)["claude"]
    claude.write_text(text)
    assert agentsetup.mcp_state(agents, "claude", claude) == "unreadable"
    agentsetup.apply(agents, ["mcp"])
    assert claude.read_text() == text


def test_an_entry_with_null_args_does_not_crash_status(agents):
    claude = dict(agents.mcp_configs)["claude"]
    claude.write_text(json.dumps({"mcpServers": {"nova": {"command": "python3", "args": None}}}))
    assert agentsetup.mcp_state(agents, "claude", claude) == "other"


def test_a_linked_config_keeps_its_link_and_non_ascii_text(agents, tmp_path):
    from dataclasses import replace
    real = tmp_path / "dotfiles" / "mcp.json"
    real.parent.mkdir()
    real.write_text('{"name": "Zażółć"}')
    link = tmp_path / "home" / ".cursor" / "linked.json"
    link.symlink_to(real)
    paths = replace(agents, mcp_configs=(("cursor", link),))
    agentsetup.apply(paths, ["mcp"])
    assert link.is_symlink() and "Zażółć" in real.read_text()
    assert json.loads(real.read_text())["mcpServers"]["nova"]["args"] == [str(SERVER)]


def test_default_paths_follow_claude_config_dir_and_codex_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (tmp_path / "cc").mkdir()
    (tmp_path / "cc" / ".claude.json").write_text("{}")
    (tmp_path / "cx").mkdir()
    (tmp_path / "cx" / "config.toml").write_text("")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(agentsetup.shutil, "which", lambda name: None)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cc"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "cx"))
    from nova.config import Config
    cfg = Config(vault_dir=tmp_path / "v", data_dir=tmp_path / "d")
    assert agentsetup.Paths.default(cfg).mcp_configs == (
        ("claude", tmp_path / "cc" / ".claude.json"), ("codex", tmp_path / "cx" / "config.toml"))
