"""The Overview's System section: the machine, NOVA's services, chores, skills, Jev today, one verdict.

Collectors and a health rollup, read from inside NOVA:
/proc and statfs, `systemctl --user show`, NOVA's own database and Jev's logs. Read-only.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import statistics
import subprocess
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from . import runs, schedules

UNITS = ("nova.service", "nova-runner.service")
# the PoC's thresholds
WARN_PCT, ERROR_PCT = 85, 95
WARN_LOAD, ERROR_LOAD = 0.9, 1.5
HEARTBEAT_WARN_S, HEARTBEAT_STALE_S = 60, 180
BUDGET_WARN, BUDGET_ERROR = 0.90, 0.95


def is_wsl(env=os.environ, interop: Path = Path("/proc/sys/fs/binfmt_misc/WSLInterop")) -> bool:
    """Whether this is Windows Subsystem for Linux. The interop file is the sure sign: the systemd user
    environment (NOVA's services) usually lacks WSL_DISTRO_NAME."""
    return bool(env.get("WSL_DISTRO_NAME")) or interop.exists()


def _systemctl(argv, **kw):
    return subprocess.run(argv, capture_output=True, text=True, timeout=5, **kw)


# -- the machine ------------------------------------------------------------------

def _meminfo(proc: Path) -> dict[str, int]:
    found = {}
    for line in (proc / "meminfo").read_text().splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts:
            found[key] = int(parts[0]) * 1024
    return found


def host(proc: Path = Path("/proc"), root: str = "/", load: Callable = os.getloadavg,
         cpus: int | None = None, hostname: str | None = None) -> dict:
    mem = _meminfo(proc)
    total = mem.get("MemTotal", 0)
    used = total - mem.get("MemAvailable", mem.get("MemFree", 0))
    disk = os.statvfs(root)
    disk_total = disk.f_blocks * disk.f_frsize
    disk_free = disk.f_bavail * disk.f_frsize
    disk_used = disk_total - disk.f_bfree * disk.f_frsize
    return {
        "hostname": hostname or socket.gethostname(),
        "uptime_s": int(float((proc / "uptime").read_text().split()[0])),
        "cpus": cpus or os.cpu_count() or 1,
        "load": [round(x, 2) for x in load()],
        "mem": {"total": total, "used": used, "used_pct": round(used * 100 / total, 1) if total else 0},
        "disk": {"mount": root, "total": disk_total, "used": disk_used, "free": disk_free,
                 "used_pct": round(disk_used * 100 / (disk_used + disk_free), 1) if disk_used + disk_free else 0},
    }


# -- NOVA's services ----------------------------------------------------------------

def _units(run) -> dict[str, dict]:
    out = run(["systemctl", "--user", "show", *UNITS, "-p", "Id,ActiveState,ActiveEnterTimestamp,NRestarts",
               "--timestamp=unix"]).stdout
    found: dict[str, dict] = {}
    for block in out.strip().split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        stamp = fields.get("ActiveEnterTimestamp", "").lstrip("@")
        since = (datetime.fromtimestamp(int(stamp), timezone.utc).isoformat()
                 if stamp.isdigit() and int(stamp) > 0 else None)
        restarts = fields.get("NRestarts", "")
        found[fields.get("Id", "")] = {"state": fields.get("ActiveState", "unknown"), "since": since,
                                       "restarts": int(restarts) if restarts.isdigit() else None}
    return found


def services(db: sqlite3.Connection, run=None) -> dict:
    try:
        units = _units(run or _systemctl)
    except (OSError, subprocess.SubprocessError, ValueError):
        units = {}
    unknown = {"state": "unknown", "since": None, "restarts": None}
    core = dict(units.get("nova.service", unknown))
    runner = dict(units.get("nova-runner.service", unknown))
    beat = runs.read_heartbeat(db)
    info = (beat or {}).get("info") or {}
    runner.update({
        "heartbeat_age_s": round(time.time() - beat["at"], 1) if beat else None,
        "slots_in_use": beat["slots_in_use"] if beat else 0,
        "max_parallel": info.get("max_parallel"),
        "draining": bool(info.get("draining")),
        "backends": info.get("backends") or {},
        "models": len((info.get("models") or {}).get("opencode") or []),
    })
    return {"core": core, "runner": runner}


# -- chores and skills ---------------------------------------------------------------

def schedule_summary(db: sqlite3.Connection) -> dict:
    items = []
    for s in schedules.list_schedules(db):
        last = runs.get_run(db, s.last_run_id) if s.last_run_id else None
        items.append({"id": s.id, "label": s.label, "cron": s.cron, "run_at": s.run_at, "enabled": bool(s.enabled),
                      "next_run_at": s.next_run_at, "last_run_at": s.last_run_at,
                      "last_status": last.status if last else None, "model": s.model})
    upcoming = sorted((i for i in items if i["enabled"] and i["next_run_at"]), key=lambda i: i["next_run_at"])
    return {"total": len(items), "enabled": sum(1 for i in items if i["enabled"]),
            "next": upcoming[0] if upcoming else None,
            "failing": [i for i in items if i["last_status"] == "error"], "items": items}


def skill_summary(listed: list[dict]) -> dict:
    count = lambda status: sum(1 for s in listed if s.get("status") == status)  # noqa: E731
    return {"total": len(listed), "active": count("active"), "inactive": count("inactive"),
            "archived": count("archived"), "quarantined": count("quarantined"),
            "findings": sum(int(s.get("securityFindings") or 0) for s in listed),
            "dangerous": sum(1 for s in listed if s.get("securityVerdict") == "dangerous")}


# -- Jev today ---------------------------------------------------------------------

def jev_today(dirs: list[Path]) -> dict:
    """Today's Jev calls across its logs (NOVA's own and any [jev] log_dirs)."""
    today = datetime.now().strftime("%Y-%m-%d")
    by_feature: dict[str, int] = {}
    latencies: list[int] = []
    gate = blocks = asked = 0
    for folder in dirs:
        for path in sorted(folder.glob("*.jsonl")) if folder.is_dir() else []:
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in lines:
                if f'"ts": "{today}' not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not row.get("called"):
                    continue
                by_feature[path.stem] = by_feature.get(path.stem, 0) + 1
                if isinstance(row.get("latency_ms"), (int, float)):
                    latencies.append(row["latency_ms"])
                if path.stem == "gate":
                    gate += 1
                    blocks += row.get("decision") == "deny"
                    asked += row.get("decision") == "ask_human"
    return {"decisions": sum(by_feature.values()), "gate_checks": gate, "blocks": blocks, "asked": asked,
            "median_ms": int(statistics.median(latencies)) if latencies else None, "by_feature": by_feature}


# -- one verdict ---------------------------------------------------------------------

def verdict(data: dict) -> dict:
    """ok / warn / error, and every reason (the PoC's rules)."""
    reasons: list[dict] = []

    def add(level: str, text: str) -> None:
        reasons.append({"level": level, "text": text})

    hst = data.get("host") or {}
    for key, label in (("disk", "Disk"), ("mem", "Memory")):
        pct = (hst.get(key) or {}).get("used_pct", 0)
        if pct >= ERROR_PCT:
            add("error", f"{label} is {pct:.0f} % full")
        elif pct >= WARN_PCT:
            add("warn", f"{label} is {pct:.0f} % full")
    per_cpu = (hst.get("load") or [0])[0] / max(hst.get("cpus") or 1, 1)
    if per_cpu >= ERROR_LOAD:
        add("error", f"Load is {per_cpu:.1f} per CPU")
    elif per_cpu >= WARN_LOAD:
        add("warn", f"Load is {per_cpu:.1f} per CPU")

    svc = data.get("services") or {}
    for key, unit in (("core", "nova"), ("runner", "nova-runner")):
        state = (svc.get(key) or {}).get("state")
        if state and state not in ("active", "unknown"):
            add("error", f"{unit} is {state}")
    runner = svc.get("runner") or {}
    age = runner.get("heartbeat_age_s")
    if age is None and runner.get("state") == "active":
        add("warn", "The runner is starting (no heartbeat yet)")
    elif age is None or age > HEARTBEAT_STALE_S:
        add("error", "The runner's heartbeat is missing: no runs or chores can start")
    elif age > HEARTBEAT_WARN_S:
        add("warn", f"The runner's heartbeat is {age:.0f} s old")
    if runner.get("draining"):
        add("warn", "The runner is draining (stopping after the runs in hand)")
    for name, up in (runner.get("backends") or {}).items():
        if not up:
            add("warn", f"The {name} backend is not available")

    for item in (data.get("schedules") or {}).get("failing") or []:
        add("warn", f"The last {item['label']} run failed")
    quarantined = (data.get("skills") or {}).get("quarantined") or 0
    if quarantined:
        add("warn", f"{quarantined} skill{'s are' if quarantined > 1 else ' is'} quarantined")
    mem = data.get("memory") or {}
    if mem.get("budget"):
        share = mem.get("used", 0) / mem["budget"]
        if share >= BUDGET_ERROR:
            add("error", f"The memory budget is {share:.0%} used")
        elif share >= BUDGET_WARN:
            add("warn", f"The memory budget is {share:.0%} used")
    for c in data.get("connections") or []:
        if c.get("state") in ("down", "warn"):
            add("error" if c["state"] == "down" else "warn", f"{c.get('name', c.get('id'))}: {c.get('detail', '')}")

    status = "error" if any(r["level"] == "error" for r in reasons) else "warn" if reasons else "ok"
    return {"status": status, "reasons": sorted(reasons, key=lambda r: r["level"] != "error")}
