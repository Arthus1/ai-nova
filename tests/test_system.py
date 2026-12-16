"""The Overview's System section: host, services, schedules, skills, Jev today, and one verdict."""
import json
import time
from datetime import datetime, timedelta

import pytest

from nova import runs, schedules, system
from nova.store import open_db

MEMINFO = "MemTotal:       16000000 kB\nMemFree:         1000000 kB\nMemAvailable:    6000000 kB\n"


def test_host(tmp_path):
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "meminfo").write_text(MEMINFO)
    (proc / "uptime").write_text("695656.12 1234.5\n")
    host = system.host(proc=proc, root="/", load=lambda: (0.5, 0.4, 0.3), cpus=16, hostname="nova-host")
    assert host["hostname"] == "nova-host" and host["uptime_s"] == 695656 and host["cpus"] == 16
    assert host["load"] == [0.5, 0.4, 0.3]
    assert host["mem"] == {"total": 16000000 * 1024, "used": 10000000 * 1024, "used_pct": 62.5}
    assert 0 < host["disk"]["used_pct"] < 100 and host["disk"]["mount"] == "/"


def fake_systemctl(states):
    def run(argv, **kw):
        out = []
        for unit in [a for a in argv if a.endswith(".service")]:
            state, since, restarts = states[unit]
            out += [f"Id={unit}", f"ActiveState={state}", f"ActiveEnterTimestamp=@{since}", f"NRestarts={restarts}", ""]
        return type("R", (), {"stdout": "\n".join(out), "returncode": 0})()
    return run


def test_services(cfg):
    db = open_db(cfg.db_path)
    runs.write_heartbeat(db, 1, 1, {"backends": {"claude": True, "opencode": False}, "max_parallel": 2,
                                    "draining": False, "models": {"opencode": ["a", "b"]}})
    found = system.services(db, run=fake_systemctl({"nova.service": ("active", 1795520296, 0),
                                                    "nova-runner.service": ("failed", 0, 3)}))
    core, runner = found["core"], found["runner"]
    assert core["state"] == "active" and core["restarts"] == 0 and core["since"].startswith("20")
    assert runner["state"] == "failed" and runner["restarts"] == 3 and runner["since"] is None
    assert runner["slots_in_use"] == 1 and runner["max_parallel"] == 2 and runner["heartbeat_age_s"] < 5
    assert runner["backends"] == {"claude": True, "opencode": False} and runner["models"] == 2


def test_schedules_next_and_last_results(cfg):
    db = open_db(cfg.db_path)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    now = datetime(2026, 11, 24, 12, 0).astimezone()
    (cfg.skills_dir / "dream").mkdir(exist_ok=True)
    (cfg.skills_dir / "dream" / "SKILL.md").write_text("---\nname: dream\n---\n")
    schedules.seed_chores(db, cfg, now)
    chores = schedules.list_schedules(db)
    failed = runs.create_run(db, prompt="x", skill="dream")
    runs.update_run(db, failed.id, status="error")
    db.execute("UPDATE schedules SET last_run_id = ? WHERE id = ?", (failed.id, chores[0].id))
    db.commit()
    found = system.schedule_summary(db)
    assert found["total"] == len(chores) and found["enabled"] == len(chores)
    assert found["next"]["next_run_at"] == min(c.next_run_at for c in chores)
    assert [i["label"] for i in found["failing"]] == [chores[0].label]
    assert next(i for i in found["items"] if i["id"] == chores[0].id)["last_status"] == "error"


def test_skill_summary():
    # NOVA's skill list gives securityFindings as a count
    listed = [{"status": "active", "securityFindings": 2, "securityVerdict": "safe"},
              {"status": "active", "securityFindings": 0, "securityVerdict": "dangerous"},
              {"status": "inactive", "securityFindings": 1},
              {"status": "quarantined", "securityFindings": 1, "securityVerdict": "dangerous"}]
    assert system.skill_summary(listed) == {"total": 4, "active": 2, "inactive": 1, "archived": 0,
                                            "quarantined": 1, "findings": 4, "dangerous": 2}


def test_jev_today(tmp_path):
    today = datetime.now().strftime("%Y-%m-%d")
    dash, mine = tmp_path / "dash", tmp_path / "nova"
    dash.mkdir(), mine.mkdir()
    lines = {
        dash / "gate.jsonl": [{"ts": f"{today}T09:00:00", "called": True, "decision": "approve", "latency_ms": 100},
                              {"ts": f"{today}T09:01:00", "called": True, "decision": "deny", "latency_ms": 300},
                              {"ts": f"{today}T09:02:00", "called": True, "decision": "ask_human", "latency_ms": 200},
                              {"ts": "2026-01-01T09:00:00", "called": True, "decision": "deny", "latency_ms": 9}],
        dash / "turn.jsonl": [{"ts": f"{today}T10:00:00", "called": True, "latency_ms": 250},
                              {"ts": f"{today}T10:01:00", "called": False}],
        mine / "lanes.jsonl": [{"ts": f"{today}T11:00:00", "called": True, "lane": "small", "latency_ms": 210}],
    }
    for path, rows in lines.items():
        path.write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n")
    found = system.jev_today([dash, mine])
    assert found == {"decisions": 5, "gate_checks": 3, "blocks": 1, "asked": 1, "median_ms": 210,
                     "by_feature": {"gate": 3, "turn": 1, "lanes": 1}}


GOOD = {"host": {"cpus": 16, "load": [1.0, 1, 1], "mem": {"used_pct": 40}, "disk": {"used_pct": 30}},
        "services": {"core": {"state": "active"}, "runner": {"state": "active", "heartbeat_age_s": 1, "draining": False,
                                                              "backends": {"claude": True}}},
        "schedules": {"failing": []}, "skills": {"quarantined": 0}, "memory": {"used": 100, "budget": 1000},
        "connections": [{"id": "ollama", "name": "Ollama", "state": "ok", "detail": "loaded"}]}


def with_(change):
    data = json.loads(json.dumps(GOOD))
    change(data)
    return system.verdict(data)


def test_verdict_all_good():
    assert system.verdict(GOOD) == {"status": "ok", "reasons": []}


@pytest.mark.parametrize("change,status,text", [
    (lambda d: d["host"]["disk"].update(used_pct=96), "error", "Disk"),
    (lambda d: d["host"]["mem"].update(used_pct=88), "warn", "Memory"),
    (lambda d: d["host"].update(load=[24.0, 1, 1]), "error", "Load"),
    (lambda d: d["services"]["runner"].update(state="failed"), "error", "nova-runner"),
    (lambda d: d["services"]["runner"].update(heartbeat_age_s=90), "warn", "heartbeat"),
    (lambda d: d["services"]["runner"].update(draining=True), "warn", "draining"),
    (lambda d: d["services"]["runner"]["backends"].update(opencode=False), "warn", "opencode"),
    (lambda d: d["schedules"].update(failing=[{"label": "dream"}]), "warn", "dream"),
    (lambda d: d["skills"].update(quarantined=2), "warn", "quarantined"),
    (lambda d: d["memory"].update(used=960), "error", "budget"),
    (lambda d: d["connections"].append({"id": "tuya", "name": "Tuya", "state": "down", "detail": "no token"}), "error", "Tuya"),
    (lambda d: d["connections"].append({"id": "jev", "name": "Jev", "state": "warn", "detail": "slow"}), "warn", "Jev"),
])
def test_verdict_reasons(change, status, text):
    found = with_(change)
    assert found["status"] == status and any(text in r["text"] for r in found["reasons"])


def test_a_runner_that_is_starting_is_a_warning_not_an_error():
    found = with_(lambda d: d["services"]["runner"].update(heartbeat_age_s=None))
    assert found["status"] == "warn" and [r["text"] for r in found["reasons"]] == ["The runner is starting (no heartbeat yet)"]
    found = with_(lambda d: d["services"]["runner"].update(heartbeat_age_s=None, state="inactive"))
    assert found["status"] == "error" and any("heartbeat is missing" in r["text"] for r in found["reasons"])


def test_is_wsl(tmp_path):
    none = tmp_path / "WSLInterop"
    assert not system.is_wsl({}, none) and not system.is_wsl({"WSL_DISTRO_NAME": ""}, none)
    assert system.is_wsl({"WSL_DISTRO_NAME": "FedoraLinux-45"}, none)
    none.write_text("")
    assert system.is_wsl({}, none)  # the systemd user environment has no WSL_DISTRO_NAME


def test_the_endpoint(cfg, monkeypatch):
    from fastapi.testclient import TestClient
    from nova.api import create_app
    from nova.net import Outbound
    from test_api import ApiShelf
    from test_chat import FakeBrain
    monkeypatch.setattr(system, "_systemctl", fake_systemctl({"nova.service": ("active", int(time.time()) - 60, 0),
                                                              "nova-runner.service": ("active", int(time.time()) - 60, 0)}))
    app = create_app(cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound())
    with TestClient(app, base_url="http://127.0.0.1:4700") as client:
        found = client.get("/api/system").json()
    assert set(found) >= {"generated_at", "verdict", "host", "services", "schedules", "skills", "jev", "memory"}
    assert found["services"]["core"]["state"] == "active" and found["verdict"]["status"] in ("ok", "warn", "error")
