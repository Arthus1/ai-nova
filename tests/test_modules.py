"""The optional Home and Kitchen modules: config, routes, MCP tools, commands, preflight and `nova module`."""
import json
import tomllib
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from nova import cli, commands, modules, skills
from nova.api import create_app
from nova.chat import run_turn
from nova.config import Config, load_config
from nova.connections import Connections
from nova.net import Outbound
from nova.preflight import home_checks, kitchen_checks
from nova.store import open_db

from test_api import ApiShelf, BASE
from test_chat import FakeBrain, make_deps
from test_commands import jev_says, FakeJev, said, turn
from test_nova_mcp import KITCHEN_TOOLS, talk

TOML = '# my notes\n[server]\nport = 4700  # keep\n\n[kitchen]\n# enabled = true\nlanguage = "pl-PL"\n'


def test_config_modules_default_to_on_and_read_enabled(tmp_path):
    absent = load_config(tmp_path / "none.toml")
    assert absent.home_enabled and absent.kitchen_enabled
    conf = tmp_path / "nova.toml"
    conf.write_text("[home]\nenabled = false\n[kitchen]\nenabled = false\n")
    off = load_config(conf)
    assert not off.home_enabled and not off.kitchen_enabled


def client_for(cfg):
    dist = cfg.ui_dist
    (dist / "assets").mkdir(parents=True, exist_ok=True)
    (dist / "index.html").write_text("<!doctype html><title>NOVA</title>")
    return TestClient(create_app(cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound()), base_url=BASE)


def test_a_module_that_is_off_has_no_routes_and_the_brain_says_so(corpus_cfg):
    with client_for(replace(corpus_cfg, home_enabled=False, kitchen_enabled=False)) as c:
        assert c.get("/api/home/status").status_code == 404
        assert c.get("/api/kitchen/v1/filters").status_code == 404
        assert c.get("/api/brain").json()["modules"] == {"home": False, "kitchen": False}
    with client_for(replace(corpus_cfg, home_enabled=False)) as c:
        assert c.get("/api/home/status").status_code == 404
        assert c.get("/api/kitchen/v1/session").status_code == 200
        assert c.get("/api/brain").json()["modules"] == {"home": False, "kitchen": True}


def test_both_modules_on_keep_their_routes(corpus_cfg):
    with client_for(corpus_cfg) as c:
        assert c.get("/api/home/status").status_code == 200
        assert c.get("/api/brain").json()["modules"] == {"home": True, "kitchen": True}


def test_the_mcp_server_lists_no_tool_of_a_module_that_is_off(tmp_path):
    conf = tmp_path / "nova.toml"
    conf.write_text("[home]\nenabled = false\n[kitchen]\nenabled = false\n")
    listed = lambda extra: {t["name"] for t in talk("http://127.0.0.1:9", [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}], extra)[0]["result"]["tools"]}
    names = listed({"NOVA_CONFIG": str(conf)})
    assert not any(n.startswith(("home_", "kitchen_")) for n in names) and "memory_search" in names
    conf.write_text("[home]\nenabled = false\n")
    names = listed({"NOVA_CONFIG": str(conf)})
    assert set(KITCHEN_TOOLS) <= names and "home_control" not in names
    answer = talk("http://127.0.0.1:9", [{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                          "params": {"name": "home_control", "arguments": {}}}],
                  {"NOVA_CONFIG": str(conf)})[0]
    assert answer["error"]["code"] == -32602


async def test_a_home_command_with_home_off_says_so_and_calls_no_ha(corpus_cfg):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(500)

    deps = replace(make_deps(replace(corpus_cfg, home_enabled=False), FakeBrain()),
                   outbound=Outbound(httpx.MockTransport(handler)),
                   jev=FakeJev(jev_says("turn off the kitchen light", "home", text="kitchen light", change="off")))
    evts = await turn(deps, "turn off the kitchen light")
    assert said(evts) == "The Home module is not installed. Add it with: uv run nova module add home"
    assert calls == [] and deps.pending == {}


async def test_a_meal_sentence_with_kitchen_off_is_answered_as_chat(corpus_cfg):
    deps = make_deps(replace(corpus_cfg, kitchen_enabled=False), FakeBrain())
    evts = await turn(deps, "co na obiad")
    assert not any(name in ("confirm", "route") and data.get("route", "confirm") == "confirm-run" for name, data in evts)
    assert any(name == "token" for name, _ in evts)
    voiced = await turn(make_deps(replace(corpus_cfg, kitchen_enabled=False), FakeBrain()), "co na obiad?", voice=True)
    assert not any(data.get("route") == "confirm-run" for _, data in voiced)


def test_preflight_reports_off_for_a_module_that_is_off():
    assert [c.status for c in kitchen_checks(False, None, None, "never")] == ["off", "off"]
    assert "uv run nova module add kitchen" in kitchen_checks(False, None, None, "never")[0].detail
    (check,) = home_checks({"off": True})
    assert check.status == "off" and check.detail == "module not installed (uv run nova module add home)"


async def test_connections_leave_out_home_assistant_and_tuya_when_home_is_off(tmp_path, corpus_cfg):
    def probes(cfg):
        checker = Connections(cfg, open_db(cfg.db_path), Outbound(httpx.MockTransport(lambda r: httpx.Response(200))),
                              version="0.1.0")
        return {p[0] for p in checker.probes()}

    assert {"home-assistant", "tuya"} <= probes(corpus_cfg)
    assert not {"home-assistant", "tuya"} & probes(replace(corpus_cfg, home_enabled=False))


# nova module

@pytest.fixture
def box(corpus_cfg, tmp_path, monkeypatch):
    conf = tmp_path / "nova.toml"
    conf.write_text(TOML)
    monkeypatch.setenv("NOVA_CONFIG", str(conf))
    cfg = replace(corpus_cfg, claude_home=tmp_path / "claude")
    skill = cfg.claude_home / "skills" / "kitchen-meals"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: kitchen-meals\ndescription: meals\n---\nbody\n")
    (cfg.kitchen_dir / "img").mkdir(parents=True)
    (cfg.kitchen_dir / "session.json").write_text("{}")
    restarts = []
    monkeypatch.setattr(modules, "restart_services", lambda: restarts.append(1) or "Restarted.")
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    return cfg, conf, restarts


def test_remove_moves_the_data_archives_the_skill_and_add_puts_it_back(box, capsys):
    cfg, conf, restarts = box
    assert cli.main(["module", "remove", "kitchen", "--yes"]) == 0
    assert not cfg.kitchen_dir.exists() and len(restarts) == 1
    (backup,) = (cfg.data_dir / "backups").glob("module-kitchen-*")
    assert (backup / "kitchen" / "session.json").is_file()
    assert tomllib.loads(conf.read_text())["kitchen"] == {"enabled": False, "language": "pl-PL"}
    assert conf.read_text() == TOML.replace("# enabled = true", "enabled = false")  # the rest byte-identical
    folders = skills.Folders.from_config(cfg)
    assert skills.find_skill(folders, "kitchen-meals") is None
    assert skills.find_skill(folders, "kitchen-meals", include_archived=True) is not None
    assert cli.main(["module", "add", "kitchen"]) == 0
    assert (cfg.kitchen_dir / "session.json").is_file() and not backup.exists() and len(restarts) == 2
    assert tomllib.loads(conf.read_text())["kitchen"]["enabled"] is True
    assert skills.find_skill(folders, "kitchen-meals") is not None
    assert "Kitchen page" in capsys.readouterr().out


def test_remove_without_a_terminal_or_yes_refuses(box, capsys):
    cfg, conf, restarts = box
    assert cli.main(["module", "remove", "kitchen"]) == 1  # pytest's stdin is not a terminal
    assert conf.read_text() == TOML and cfg.kitchen_dir.exists() and restarts == []
    assert "--yes" in capsys.readouterr().out


def test_home_files_move_and_list_shows_state(box, capsys):
    cfg, conf, _ = box
    cfg.home_config_file.write_text("{}")
    cfg.tuya_config_file.write_text("{}")
    assert cli.main(["module"]) == 0
    assert "home-assistant.json, tuya-cloud.json" in capsys.readouterr().out
    assert cli.main(["module", "remove", "home", "--yes"]) == 0
    (backup,) = (cfg.data_dir / "backups").glob("module-home-*")
    assert sorted(p.name for p in backup.iterdir()) == ["home-assistant.json", "tuya-cloud.json"]
    assert not cfg.home_config_file.exists() and tomllib.loads(conf.read_text())["home"]["enabled"] is False


def fake_systemctl(monkeypatch, tmp_path, active=True, environment=""):
    """modules.subprocess.run answers for systemctl; the calls are recorded, nothing real runs."""
    calls = []

    class Done:
        def __init__(self, code=0, out=""):
            self.returncode, self.stdout = code, out

    def run(argv, **kw):
        calls.append(argv)
        if "is-active" in argv:
            return Done(0 if active else 3)
        return Done(0, environment) if "show" in argv else Done()

    monkeypatch.setattr(modules.subprocess, "run", run)
    return calls


def restarted(calls):
    return any("restart" in c for c in calls)


def test_restart_says_so_when_the_service_is_not_running(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVA_CONFIG", str(tmp_path / "nova.toml"))
    calls = fake_systemctl(monkeypatch, tmp_path, active=False)
    assert modules.restart_services() == "Restart NOVA to apply." and not restarted(calls)


def test_restart_only_when_the_service_reads_the_edited_file(monkeypatch, tmp_path):
    mine, other = tmp_path / "nova.toml", tmp_path / "other.toml"
    monkeypatch.setenv("NOVA_CONFIG", str(mine))
    calls = fake_systemctl(monkeypatch, tmp_path, environment=f"PATH=/bin NOVA_CONFIG={other}")
    assert modules.restart_services() == "Restart NOVA to apply." and not restarted(calls)
    calls = fake_systemctl(monkeypatch, tmp_path, environment=f"PATH=/bin NOVA_CONFIG={mine}")
    assert modules.restart_services() == "Restarted nova and nova-runner." and restarted(calls)


def test_without_NOVA_CONFIG_the_service_reads_the_default_under_its_own_home(monkeypatch, tmp_path):
    service_home = tmp_path / "svc"
    monkeypatch.setattr(modules.pwd, "getpwuid", lambda uid: type("P", (), {"pw_dir": str(service_home)})())
    edited = service_home / ".config" / "nova" / "nova.toml"
    monkeypatch.setenv("NOVA_CONFIG", str(edited))
    calls = fake_systemctl(monkeypatch, tmp_path, environment="PATH=/bin")
    assert modules.restart_services() == "Restarted nova and nova-runner." and restarted(calls)
    monkeypatch.setenv("NOVA_CONFIG", str(tmp_path / "elsewhere.toml"))  # a temp HOME's config: no restart
    calls = fake_systemctl(monkeypatch, tmp_path, environment="PATH=/bin")
    assert modules.restart_services() == "Restart NOVA to apply." and not restarted(calls)


def test_a_first_move_that_fails_leaves_no_empty_backup_and_add_skips_empty_backups(box, monkeypatch):
    cfg, _, _ = box
    real = modules.shutil.move
    monkeypatch.setattr(modules.shutil, "move", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    assert cli.main(["module", "remove", "kitchen", "--yes"]) == 1
    assert not list((cfg.data_dir / "backups").glob("module-kitchen-*"))
    monkeypatch.setattr(modules.shutil, "move", real)
    assert cli.main(["module", "remove", "kitchen", "--yes"]) == 0
    (full,) = (cfg.data_dir / "backups").glob("module-kitchen-*")
    (cfg.data_dir / "backups" / "module-kitchen-99999999-999999").mkdir()  # newer by name, but empty
    assert cli.main(["module", "add", "kitchen"]) == 0
    assert cfg.kitchen_dir.exists() and not full.exists()


def test_a_failed_restore_names_the_item(box, monkeypatch, capsys):
    cfg, _, _ = box
    assert cli.main(["module", "remove", "kitchen", "--yes"]) == 0
    monkeypatch.setattr(modules.shutil, "move", lambda *a: (_ for _ in ()).throw(OSError("no space")))
    assert cli.main(["module", "add", "kitchen"]) == 1
    assert "could not restore kitchen" in capsys.readouterr().out


def test_a_failed_switch_off_names_the_backup(box, monkeypatch, capsys):
    cfg, _, _ = box
    monkeypatch.setattr(modules, "_set_enabled", lambda n, v: "could not write")
    assert cli.main(["module", "remove", "kitchen", "--yes"]) == 1
    (backup,) = (cfg.data_dir / "backups").glob("module-kitchen-*")
    assert str(backup) in capsys.readouterr().out


def test_the_backup_folders_are_private_and_a_second_one_in_the_same_second_gets_a_number(box):
    cfg, _, _ = box
    first = modules._backup_folder(cfg, "kitchen")
    second = modules._backup_folder(cfg, "kitchen")
    assert first != second and second.parent == first.parent
    assert all((p.stat().st_mode & 0o777) == 0o700 for p in (first, second, first.parent))


def test_remove_makes_a_private_backup_folder(box):
    cfg, _, _ = box
    assert cli.main(["module", "remove", "kitchen", "--yes"]) == 0
    (backup,) = (cfg.data_dir / "backups").glob("module-kitchen-*")
    assert (backup.stat().st_mode & 0o777) == 0o700 and ((cfg.data_dir / "backups").stat().st_mode & 0o777) == 0o700


def test_remove_with_nothing_on_disk_switches_off_and_makes_no_backup(box):
    cfg, conf, restarts = box
    cfg.home_config_file.unlink(missing_ok=True)
    assert cli.main(["module", "remove", "home", "--yes"]) == 0
    assert tomllib.loads(conf.read_text())["home"]["enabled"] is False
    assert not (cfg.data_dir / "backups").exists() and len(restarts) == 1


def test_add_restores_only_what_is_missing_and_never_overwrites(box, capsys):
    cfg, _, _ = box
    cfg.home_config_file.write_text('{"old": 1}')
    cfg.tuya_config_file.write_text("{}")
    assert cli.main(["module", "remove", "home", "--yes"]) == 0
    cfg.home_config_file.write_text('{"new": 1}')  # something already on disk again
    assert cli.main(["module", "add", "home"]) == 0
    assert cfg.home_config_file.read_text() == '{"new": 1}' and cfg.tuya_config_file.read_text() == "{}"
    (backup,) = (cfg.data_dir / "backups").glob("module-home-*")  # the skipped one stays in the backup
    assert [p.name for p in backup.iterdir()] == ["home-assistant.json"]
    assert "not overwritten" in capsys.readouterr().out


def test_a_non_bool_enabled_is_refused_before_anything_moves(box, capsys):
    cfg, conf, restarts = box
    conf.write_text('[kitchen]\nenabled = "false"\n')
    assert cli.main(["module", "remove", "kitchen", "--yes"]) == 1
    assert cfg.kitchen_dir.exists() and not (cfg.data_dir / "backups").exists() and restarts == []
    assert "enabled = 'false'" in capsys.readouterr().out and cli.main(["module", "add", "kitchen"]) == 1


def test_a_failed_move_leaves_enabled_alone(box, monkeypatch, capsys):
    cfg, conf, restarts = box
    monkeypatch.setattr(modules.shutil, "move", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    assert cli.main(["module", "remove", "kitchen", "--yes"]) == 1
    assert conf.read_text() == TOML and restarts == [] and "disk full" in capsys.readouterr().out


async def test_a_confirmed_home_change_does_nothing_when_home_is_off(corpus_cfg):
    deps = make_deps(replace(corpus_cfg, home_enabled=False), FakeBrain())
    out = await commands.change_home(deps, commands.Command("home", {"entity_id": "light.kitchen", "name": "K",
                                                                    "service": "turn_off", "domain": "light"}, "fixed", 1.0))
    assert out.answer == commands.HOME_MODULE_OFF
