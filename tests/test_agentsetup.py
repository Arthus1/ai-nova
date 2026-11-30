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
        "claude-code": "other", "opencode": "other", "jevq": "other", "local-agent": "other"}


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
    # opencode: NOVA's plugin with the hooks' real path; the old one moved into the backup, the unrelated one kept
    plugin = (machine.opencode_plugins / "nova.ts").read_text()
    assert str(machine.agents / "nova_hooks.py") in plugin and "__NOVA_HOOKS__" not in plugin
    assert not (machine.opencode_plugins / "old.ts").exists() and (folder / ".config/opencode/plugins/old.ts").exists()
    assert (machine.opencode_plugins / "unrelated.ts").exists()
    # links and the local agent
    assert Path((machine.bin_dir / "jevq").resolve()) == (machine.agents / "jevq.py").resolve()
    assert (folder / ".local/bin/jevq.link").read_text().strip().endswith("old-jevq.py")
    toml = machine.nova_toml.read_text()
    assert f'local_agent = "{machine.agents / "local_memory_agent.py"}"' in toml and "max_parallel = 2" in toml
    assert {info["state"] for info in agentsetup.status(machine).values()} == {"nova"}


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
    assert not (machine.opencode_plugins / "nova.ts").exists() and not (machine.bin_dir / "jevq").exists()
    assert "local_agent" not in machine.nova_toml.read_text()


def test_one_target_at_a_time(machine):
    agentsetup.apply(machine, ["local-agent"])
    assert agentsetup.status(machine)["local-agent"]["state"] == "nova"
    assert agentsetup.status(machine)["claude-code"]["state"] == "other"


def test_the_plugin_template_and_the_hooks_exist():
    assert "__NOVA_HOOKS__" in (agentsetup.AGENTS / "opencode" / "nova.ts").read_text()
    for name in ("nova_hooks.py", "jevq.py", "local_memory_agent.py", "opencode/oc-continue.py"):
        assert (agentsetup.AGENTS / name).is_file(), name
