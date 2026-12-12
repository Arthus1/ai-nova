"""Skills: the folders Claude Code loads skills from, plugins, and their lifecycle. Skills are plain folders
shared with Claude Code; NOVA reads and writes them (writes run the security scan first)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from .config import Config
from .skillscan import scan


@lru_cache(maxsize=1024)
def _listing_scan(text: str):
    """scan() is pure, so listings (polled every 10 s by the Overview) reuse the verdict until the text changes."""
    return scan(text)

RESERVED_DIRS = {"synced"}
DEFAULT_DOMAIN = "general"
STATUSES = {"active", "inactive", "archived", "draft"}
CONTAINER_ROOT = "/claude"


@dataclass(frozen=True)
class Folders:
    home: Path  # ~/.claude
    skills: Path
    archive: Path
    quarantine: Path
    plugins: Path
    settings: Path

    @classmethod
    def from_config(cls, cfg: Config) -> "Folders":
        home = cfg.claude_home
        return cls(home, home / "skills", home / "skills-archive", home / "skills-quarantine",
                   home / "plugins", home / "settings.json")


# -- paths ---------------------------------------------------------------------

def is_under(base: Path, path: Path) -> bool:
    """Lexically inside `base`, after resolving `..`."""
    base = Path(os.path.abspath(base))
    path = Path(os.path.abspath(path))
    return path == base or base in path.parents


def to_host_path(text: str, folders: Folders) -> Path | None:
    """A path as a caller sent it: `/claude/...` (as a container sees ~/.claude) or a host path."""
    if not text:
        return None
    raw = Path(os.path.abspath(text))
    if raw == Path(CONTAINER_ROOT) or Path(CONTAINER_ROOT) in raw.parents:
        mapped = folders.home / raw.relative_to(CONTAINER_ROOT)
        return mapped if is_under(folders.home, mapped) else None
    if text.startswith(CONTAINER_ROOT + "/"):
        return None  # /claude/../… resolved outside /claude
    return raw


# -- frontmatter ---------------------------------------------------------------

def split_text(text: str) -> tuple[str | None, str]:
    """(YAML block, body) like gray-matter: the file starts with `---` and a later line is `---`."""
    if not text.startswith("---"):
        return None, text
    end = text.find("\n---", 3)
    if end < 0:
        return None, text
    after = text.find("\n", end + 4)
    body = "" if after < 0 else text[after + 1:]
    return text[3:end + 1].lstrip("\n"), body  # keep the last line break, as gray-matter does


def parse_frontmatter(text: str) -> tuple[dict, str]:
    block, body = split_text(text)
    if block is None:
        return {}, text
    try:
        data = yaml.safe_load(block)
    except yaml.YAMLError:
        return {}, body
    return (data if isinstance(data, dict) else {}), body


def dump_frontmatter(data: dict, body: str) -> str:
    block = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=10_000, default_flow_style=False)
    return f"---\n{block}---\n{body}"


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


# -- listing -------------------------------------------------------------------

def skill_dirs(root: Path) -> list[Path]:
    """Skill folders directly under `root` that hold a SKILL.md (linked folders included)."""
    if not root.is_dir():
        return []
    out = []
    for entry in root.iterdir():
        if entry.name.startswith(".") or entry.name in RESERVED_DIRS:
            continue
        if entry.is_dir() and (entry / "SKILL.md").is_file():
            out.append(entry)
    return sorted(out)


def _domain(data: dict) -> str:
    raw = data.get("domain")
    if raw is None and isinstance(data.get("metadata"), dict):
        raw = data["metadata"].get("domain")
    return raw.strip() if isinstance(raw, str) and raw.strip() else DEFAULT_DOMAIN


def parse_skill(folder: Path, source: str, *, status: str | None = None, quarantined: bool = False,
                prefix: str = "", plugin: str | None = None) -> dict | None:
    path = folder / "SKILL.md"
    try:
        text = read_text(path)
    except OSError:
        return None
    data, _ = parse_frontmatter(text)
    stats = data.get("execution_stats") if isinstance(data.get("execution_stats"), dict) else {}
    raw = stats.get("status") if isinstance(stats.get("status"), str) else data.get("status")
    if status is None:
        status = raw if isinstance(raw, str) and raw in STATUSES and raw != "archived" else "active"
    result = _listing_scan(text)
    skill_id = prefix + folder.name
    skill = {
        "id": skill_id,
        "name": data["name"] if isinstance(data.get("name"), str) else skill_id,
        "description": data["description"] if isinstance(data.get("description"), str) else "",
        "domain": _domain(data),
        "source": source,
        "path": os.path.abspath(path),
        "status": status,
        "securityVerdict": result.verdict,
        "securityFindings": len(result.findings),
    }
    if quarantined:
        skill["quarantined"] = True
    if plugin:
        skill["plugin"] = plugin
    return skill


def user_skills(folders: Folders) -> list[dict]:
    out = [s for d in skill_dirs(folders.skills) if (s := parse_skill(d, "user"))]
    out += [s for d in skill_dirs(folders.archive) if (s := parse_skill(d, "user", status="archived"))]
    out += [s for d in skill_dirs(folders.quarantine) if (s := parse_skill(d, "user", quarantined=True))]
    return out


def plugin_skills(folders: Folders) -> list[dict]:
    out = []
    for p in list_plugins(folders):
        for name in p["skills"]:
            skill = parse_skill(Path(p["dir"]) / "skills" / name, "plugin", prefix=f"{p['name']}:", plugin=p["key"],
                                status=None if p["enabled"] else "archived")
            if skill is None:
                continue
            if skill["domain"] == DEFAULT_DOMAIN:
                skill["domain"] = "plugins"
            if p["origin"] == "synced":
                skill["pluginSynced"] = True
            out.append(skill)
    return out


def list_skills(folders: Folders) -> list[dict]:
    """Every skill, sorted by domain then id, as GET /api/skills answers."""
    merged = user_skills(folders) + plugin_skills(folders)
    return sorted(merged, key=lambda s: (s["domain"], s["id"]))


def find_skill(folders: Folders, name: str, include_archived: bool = False) -> Path | None:
    """The folder of a user skill by name (like findSkillByName)."""
    if not name or "/" in name or ".." in name:
        return None
    for root in (folders.skills, folders.archive) if include_archived else (folders.skills,):
        if (root / name / "SKILL.md").is_file():
            return root / name
    return None


# -- plugins -------------------------------------------------------------------

def _json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _names(folder: Path, pick) -> list[str]:
    try:
        return sorted(n for e in folder.iterdir() if (n := pick(e)))
    except OSError:
        return []


def _install_dir(folders: Folders, install_path: str) -> Path | None:
    text = install_path.replace("\\", "/")
    marker = text.find("/plugins/cache/")
    folder = folders.plugins / text[marker + len("/plugins/"):] if marker >= 0 else Path(os.path.abspath(text))
    return folder if is_under(folders.plugins, folder) else None


def _describe(folder: Path, base: dict) -> dict:
    manifest = _json(folder / ".claude-plugin" / "plugin.json") or {}
    return {
        **base,
        "name": base.get("name") or str(manifest.get("name") or folder.name),
        "version": base.get("version") or str(manifest.get("version") or ""),
        "description": manifest["description"] if isinstance(manifest.get("description"), str) else "",
        "dir": str(folder),
        "skills": _names(folder / "skills", lambda e: e.name if e.is_dir() and (e / "SKILL.md").exists() else None),
        "commands": _names(folder / "commands", lambda e: e.name[:-3] if e.is_file() and e.name.endswith(".md") else None),
        "agents": _names(folder / "agents", lambda e: e.name[:-3] if e.is_file() and e.name.endswith(".md") else None),
        "hasHooks": (folder / "hooks" / "hooks.json").exists() or "hooks" in manifest,
        "hasMcp": (folder / ".mcp.json").exists() or "mcpServers" in manifest,
    }


def enabled_plugins(folders: Folders) -> dict:
    settings = _json(folders.settings) or {}
    enabled = settings.get("enabledPlugins")
    return enabled if isinstance(enabled, dict) else {}


def list_plugins(folders: Folders) -> list[dict]:
    installed = (_json(folders.plugins / "installed_plugins.json") or {}).get("plugins") or {}
    enabled = enabled_plugins(folders)
    out = []
    for key, records in installed.items():
        record = records[0] if isinstance(records, list) and records else None
        if not isinstance(record, dict) or not record.get("installPath"):
            continue
        folder = _install_dir(folders, str(record["installPath"]))
        if folder is None:
            continue
        name, _, market = key.partition("@")
        base = {"key": key, "name": name, "marketplace": market, "version": record.get("version") or "",
                "scope": record.get("scope") or "user", "origin": "installed", "enabled": enabled.get(key) is True}
        for field in ("installedAt", "lastUpdated"):
            if record.get(field):
                base[field] = record[field]
        out.append(_describe(folder, base))
    synced_root = folders.plugins / "synced"
    for bucket in _names(synced_root, lambda e: e.name if e.is_dir() and not e.name.startswith(".") else None):
        manifest = _json(synced_root / bucket / "manifest.json") or {}
        for entry in manifest.get("plugins") or []:
            folder_name = entry.get("name") if isinstance(entry, dict) and isinstance(entry.get("name"), str) else ""
            folder = synced_root / bucket / folder_name
            if not folder_name or not is_under(synced_root, folder) or not folder.exists():
                continue
            market = entry["marketplaceName"] if isinstance(entry.get("marketplaceName"), str) else "claude.ai"
            base = {"key": "", "name": "", "marketplace": market, "version": "", "scope": "synced",
                    "origin": "synced", "enabled": True}
            if isinstance(entry.get("updatedAt"), str):
                base["lastUpdated"] = entry["updatedAt"]
            described = _describe(folder, base)
            described["key"] = f"{described['name']}@{market}"
            out.append(described)
    return sorted(out, key=lambda p: p["key"])


# -- trust, usage, drafts, top (read side) --------------------------------------

USAGE_DEFAULT = {"view_count": 0, "use_count": 0, "patch_count": 0, "last_viewed_at": None, "last_used_at": None,
                 "last_patched_at": None, "provenance": "user", "pinned": 0, "absorbed_into": None, "created_at": None}
NON_SKILL_IDS = {"prompt", "swarm", "subagent", "custom", "test"}
DRAFT_PREVIEW = 4000


def _rows(con, sql: str, args: tuple = ()) -> list[dict]:
    import sqlite3
    if con is None:
        return []
    try:
        return [dict(r) for r in con.execute(sql, args).fetchall()]
    except sqlite3.Error:
        return []


def trust_keys(cfg: Config, db) -> list[str]:
    rows = _rows(db, "SELECT skill_key FROM skill_trust ORDER BY skill_key")
    return [r["skill_key"] for r in rows]


def usage_rows(cfg: Config, db) -> list[dict]:
    return _rows(db, "SELECT * FROM skill_usage ORDER BY view_count DESC")


def usage_row(cfg: Config, db, name: str) -> dict:
    rows = _rows(db, "SELECT * FROM skill_usage WHERE skill_name = ?", (name,))
    return rows[0] if rows else {"skill_name": name, **USAGE_DEFAULT}


def drafts(folders: Folders) -> list[dict]:
    out = []
    for folder in skill_dirs(folders.skills):
        path = folder / "SKILL.md"
        data, body = parse_frontmatter(read_text(path))
        if data.get("status") != "draft":
            continue
        body = body.strip()
        out.append({"name": data["name"] if isinstance(data.get("name"), str) else folder.name,
                    "domain": _domain(data),
                    "description": data["description"] if isinstance(data.get("description"), str) else "",
                    "path": str(path), "body": body[:DRAFT_PREVIEW], "truncated": len(body) > DRAFT_PREVIEW})
    return out


def top_skills(db, folders: Folders, limit: int = 10) -> list[dict]:
    """Runs per skill, counted in NOVA's runs, only for skills that exist."""
    import re
    names = {s["name"] for s in list_skills(folders)}
    counts: dict[str, dict] = {}

    def add(skill_id: str, status: str, started: str | None) -> None:
        row = counts.setdefault(skill_id, {"skill_id": skill_id, "skill_name": " + ".join(filter(None, skill_id.split("+"))),
                                           "runs": 0, "finished": 0, "errors": 0, "last_run": None})
        row["runs"] += 1
        row["finished"] += status == "finished"
        row["errors"] += status == "error"
        if started and (row["last_run"] is None or started > row["last_run"]):
            row["last_run"] = started

    for r in _rows(db, "SELECT skill, status, started_at FROM runs WHERE skill IS NOT NULL "
                       "AND status IN ('finished', 'error')"):
        add(r["skill"], r["status"], r["started_at"])
    dynamic = re.compile(r"^(kanban|child)-[a-f0-9-]+$", re.IGNORECASE)

    def registered(skill_id: str) -> bool:
        parts = [p for p in skill_id.split("+") if p]
        return (skill_id not in NON_SKILL_IDS and not dynamic.match(skill_id) and bool(parts)
                and all(p in names for p in parts))

    ranked = sorted((r for r in counts.values() if registered(r["skill_id"])), key=lambda r: -r["runs"])
    return ranked[:limit]


def scan_all(folders: Folders) -> dict:
    order = {"dangerous": 0, "caution": 1, "safe": 2}
    results = []
    for s in list_skills(folders):
        try:
            r = scan(read_text(Path(s["path"])))
        except OSError:
            continue
        results.append({"skillId": s["id"], "name": s["name"], "source": s["source"], "verdict": r.verdict,
                        "findingCount": len(r.findings), "summary": r.summary})
    results.sort(key=lambda r: order[r["verdict"]])
    counts = {"total": len(results), **{v: sum(r["verdict"] == v for r in results) for v in ("dangerous", "caution", "safe")}}
    return {"counts": counts, "results": results}


# -- writes (port of skills/manage, transition, delete, candidates, trust, usage) ---------

import re as _re
import shutil as _shutil
from datetime import date as _date, datetime as _datetime, timezone as _tz

from .skillscan import format_report

NAME = _re.compile(r"^[a-z0-9][a-z0-9._-]*$")
WRITE_FILE_PREFIXES = ("reference/", "references/", "templates/", "scripts/", "assets/")
ACTIONS = ("create", "patch", "edit", "delete", "write_file")


def _err(error: str, status: int = 400) -> tuple[int, dict]:
    return status, {"success": False, "error": error}


def _now() -> str:
    return _datetime.now(_tz.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{_datetime.now(_tz.utc).microsecond // 1000:03d}Z"


def validate_name(name: object) -> str | None:
    if not isinstance(name, str) or not name:
        return "name is required"
    if len(name) > 64:
        return "name must be at most 64 characters"
    if not NAME.match(name):
        return "name must match /^[a-z0-9][a-z0-9._-]*$/"
    return None


def validate_frontmatter(content: str) -> str | None:
    if not content.startswith("---"):
        return "Content must start with YAML frontmatter (---)"
    end = content.find("\n---", 3)
    if end < 0:
        return "Invalid frontmatter: missing closing ---"
    head = content[:end]
    if not _re.search(r"(?m)^name:\s*.+$", head):
        return "Frontmatter must include name field"
    if not _re.search(r"(?m)^description:\s*.+$", head):
        return "Frontmatter must include description field"
    return None


def _with(content: str, **changes) -> str:
    data, body = parse_frontmatter(content)
    for key, value in changes.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    return dump_frontmatter(data, body)


def _real_inside(root: Path, path: Path) -> bool:
    """Inside `root` once links are followed: a linked skill must be edited where it lives."""
    try:
        real_root, real = root.resolve(), path.resolve()
    except OSError:
        return False
    return real == real_root or real_root in real.parents


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _scan_note(result) -> str:
    return f" (warning: {result.summary})" if result.verdict == "caution" else ""


def _domain_of(path: Path) -> str:
    try:
        return _domain(parse_frontmatter(read_text(path))[0])
    except OSError:
        return DEFAULT_DOMAIN


def manage(cfg: Config, folders: Folders, db, action: str, body: dict, provenance: str | None) -> tuple[int, dict]:
    if action not in ACTIONS:
        return _err(f"action must be one of: {', '.join(ACTIONS)}")
    error = validate_name(body.get("name"))
    if error:
        return _err(error)
    domain = body.get("domain")
    if domain is not None and (not isinstance(domain, str) or not domain):
        return _err("domain must be a non-empty string")
    if isinstance(domain, str) and (".." in domain or "/" in domain or "\\" in domain):
        return _err("Invalid domain")
    name: str = body["name"]

    if action == "create":
        content = body.get("content")
        if not isinstance(content, str) or not content:
            return _err("content is required for create")
        error = validate_frontmatter(content)
        if error:
            return _err(error)
        domain = domain or "user-created"
        folder = folders.skills / name
        if not is_under(folders.skills, folder) or not _real_inside(folders.skills, folder.parent):
            return _err("Invalid skill path")
        if (folder / "SKILL.md").exists() or folder.is_symlink():
            return _err(f'Skill "{name}" already exists')
        data = parse_frontmatter(content)[0]
        text = _with(content, status="draft", domain=data.get("domain") or domain,
                     provenance=provenance or data.get("provenance"))
        result = scan(text)
        if result.verdict == "dangerous":
            return _err(f"Security scan blocked this skill:\n{format_report(result)}")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(text, encoding="utf-8")
        return 200, {"success": True, "message": f'Skill "{name}" created as draft (domain {domain}){_scan_note(result)}',
                     "path": str(folder / "SKILL.md")}

    found = find_skill(folders, name)
    if found is None:
        if action == "patch":
            return _err(f'Skill "{name}" not found (expected {folders.skills / name}/SKILL.md).')
        return _err(f'Skill "{name}" not found')
    path = found / "SKILL.md"
    if action != "delete" and not _real_inside(folders.skills, path):
        return _err(f'Skill "{name}" is a link to {found.resolve()}; edit it where it lives.')

    if action == "patch":
        old, new = body.get("old_string"), body.get("new_string")
        if not isinstance(old, str):
            return _err("old_string is required for patch")
        if not isinstance(new, str):
            return _err("new_string is required for patch")
        raw = read_text(path)
        count = raw.count(old) if old else 0
        if count == 0:
            return _err("old_string not found in SKILL.md")
        if count > 1:
            return _err("old_string must appear exactly once in SKILL.md")
        patched = raw.replace(old, new, 1)
        if validate_frontmatter(patched):
            return _err("Patch broke frontmatter; name and description are required")
        result = scan(patched)
        if result.verdict == "dangerous":
            return _err(f"Security scan blocked this patch:\n{format_report(result)}")
        _write_atomic(path, _with(patched, status="draft"))
        bump_usage(db, name, "patch_count")
        return 200, {"success": True, "message": f'Skill "{name}" patched{_scan_note(result)}', "path": str(path),
                     "domain": _domain_of(path)}

    if action == "edit":
        content = body.get("content")
        if not isinstance(content, str) or not content:
            return _err("content is required for edit")
        error = validate_frontmatter(content)
        if error:
            return _err(error)
        text = _with(content, status="draft", **({"provenance": provenance} if provenance else {}))
        result = scan(text)
        if result.verdict == "dangerous":
            return _err(f"Security scan blocked this edit:\n{format_report(result)}")
        _write_atomic(path, text)
        bump_usage(db, name, "patch_count")
        return 200, {"success": True, "message": f'Skill "{name}" updated{_scan_note(result)}', "path": str(path),
                     "domain": _domain_of(path)}

    if action == "delete":
        return 200, {"success": True, "staged": True, "skill_path": str(path),
                     "message": 'Deletion staged. Call POST /api/skills/transition with {"skill_path": "'
                                + str(path) + '", "status": "archived"} to archive.'}

    file_path, file_content = body.get("file_path"), body.get("file_content")
    if not isinstance(file_path, str) or not file_path:
        return _err("file_path is required for write_file")
    if not isinstance(file_content, str):
        return _err("file_content is required for write_file")
    if ".." in file_path or not any(file_path == p[:-1] or file_path.startswith(p) for p in WRITE_FILE_PREFIXES):
        return _err("file_path must be under reference/, references/, templates/, scripts/, or assets/")
    target = found / file_path
    if not is_under(folders.skills, target) or not _real_inside(folders.skills, target.parent if target.parent.exists() else found):
        return _err("Invalid file path")
    result = scan(file_content)
    if result.verdict == "dangerous":
        return _err(f"Security scan blocked this file:\n{format_report(result)}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(file_content, encoding="utf-8")
    return 200, {"success": True, "message": f'Wrote {file_path} for skill "{name}"', "path": str(target),
                 "domain": _domain_of(path)}


def _same_skill(a: Path, b: Path) -> bool:
    """Two copies of a skill that differ only in lifecycle metadata."""
    def files(root: Path) -> dict[str, bytes]:
        return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}
    fa, fb = files(a), files(b)
    if fa.keys() != fb.keys():
        return False
    for rel in fa:
        if fa[rel] == fb[rel]:
            continue
        if rel != "SKILL.md":
            return False
        da, ba = parse_frontmatter(fa[rel].decode("utf-8", "replace"))
        db_, bb = parse_frontmatter(fb[rel].decode("utf-8", "replace"))
        for d in (da, db_):
            d.pop("execution_stats", None)
            d.pop("status", None)
        if (da, ba.strip()) != (db_, bb.strip()):
            return False
    return True


def _move(src: Path, dest: Path) -> str | None:
    if dest.exists() or dest.is_symlink():
        if _same_skill(src, dest):
            _shutil.rmtree(src) if not src.is_symlink() else src.unlink()
            return None
        return f"A different copy of this skill already exists at {dest}. Delete one of the two copies first."
    dest.parent.mkdir(parents=True, exist_ok=True)
    _shutil.move(str(src), str(dest))
    return None


def _plugin_for(folders: Folders, path: Path) -> dict | None:
    return next((p for p in list_plugins(folders) if is_under(Path(p["dir"]), path)), None)


def set_plugin_enabled(folders: Folders, key: str, enabled: bool) -> None:
    """One `enabledPlugins` value changes; the rest of settings.json stays byte for byte."""
    text = folders.settings.read_text(encoding="utf-8")
    data = json.loads(text)
    expected = json.loads(text)
    expected.setdefault("enabledPlugins", {})[key] = enabled
    pattern = _re.compile(r'("' + _re.escape(key) + r'"\s*:\s*)(true|false)')
    if isinstance(data.get("enabledPlugins"), dict) and key in data["enabledPlugins"] and len(pattern.findall(text)) == 1:
        new_text = pattern.sub(lambda m: m.group(1) + ("true" if enabled else "false"), text)
    else:
        new_text = json.dumps(expected, indent=2) + "\n"  # a key Claude has not written yet
    if json.loads(new_text) != expected:
        raise ValueError(f"{folders.settings}: the edit would change more than enabledPlugins.{key}")
    _write_atomic(folders.settings, new_text)


def linked_to(folders: Folders, folder: Path) -> str | None:
    """Where a skill folder really lives when it is a link out of its own folder, else None."""
    try:
        real = folder.resolve()
    except OSError:
        return None
    if folder.is_symlink() or not _real_inside(folder.parent, folder):
        return str(real)
    return None


def transition(folders: Folders, skill_path: str, status: str) -> tuple[int, dict]:
    if status not in ("active", "inactive", "archived"):
        return 400, {"error": "Invalid status"}
    path = to_host_path(skill_path or "", folders)
    if path is None:
        return 400, {"error": "Invalid skill path"}
    plugin = _plugin_for(folders, path)
    if plugin:
        if plugin["origin"] == "synced":
            return 400, {"error": f"{plugin['name']} is synced from your claude.ai account; turn it off there."}
        if status == "inactive":
            return 400, {"error": "Plugin skills are either active (plugin enabled) or archived (plugin disabled)."}
        try:
            set_plugin_enabled(folders, plugin["key"], status == "active")
        except (OSError, ValueError) as exc:
            return 500, {"error": f"Could not update plugin: {exc}"}
        return 200, {"ok": True, "plugin": plugin["key"], "enabled": status == "active",
                     "affected_skills": plugin["skills"]}
    in_skills, in_archive = is_under(folders.skills, path), is_under(folders.archive, path)
    if not in_skills and not in_archive:
        return 400, {"error": "Invalid skill path"}
    folder = Path(os.path.abspath(path)).parent
    if folder in (folders.skills, folders.archive):
        return 400, {"error": "Invalid skill path"}
    target_dir = folder
    if status == "archived" and in_skills:
        target_dir = folders.archive / folder.name
    if status != "archived" and in_archive:
        target_dir = folders.skills / folder.name
    link = linked_to(folders, folder)
    if link and target_dir == folder:
        # active/inactive of a skill already in place is written into its SKILL.md, which lives elsewhere
        return 400, {"error": f'"{folder.name}" is a link to {link}. Its active/inactive state is written in that '
                              "SKILL.md, which NOVA does not change through a link; edit it where it lives, or "
                              "archive the link."}
    try:
        if target_dir != folder:
            problem = _move(folder, target_dir)
            if problem:
                return 409, {"error": problem}
        if link:
            # only the link moved: its folder (skills/ or skills-archive/) is its state; the real file is untouched
            return 200, {"ok": True, "path": str(target_dir / "SKILL.md"), "linkedTo": link}
        target = target_dir / "SKILL.md"
        if not target.is_file():
            return 404, {"error": "Skill file not found"}
        data, body = parse_frontmatter(read_text(target))
        stats = data.get("execution_stats") if isinstance(data.get("execution_stats"), dict) else {}
        stats["status"] = status
        if status == "active" or not stats.get("last_used"):  # retiring a skill is not a use
            stats["last_used"] = _date.today().isoformat()
        data["execution_stats"] = stats
        if data.get("status") == "draft":
            del data["status"]
        _write_atomic(target, dump_frontmatter(data, body))
    except OSError as exc:
        return 500, {"error": f"Could not update skill: {exc}"}
    return 200, {"ok": True, "path": str(target)}


def delete_skill(folders: Folders, skill_path: str) -> tuple[int, dict]:
    path = to_host_path(skill_path or "", folders)
    if path is None or not (is_under(folders.archive, path) or is_under(folders.quarantine, path)):
        return 400, {"error": "Only archived or quarantined skills can be permanently deleted"}
    folder = Path(os.path.abspath(path)).parent
    if folder in (folders.archive, folders.quarantine) or not folder.exists():
        return 404, {"error": "Skill directory not found"}
    folder.unlink() if folder.is_symlink() else _shutil.rmtree(folder)
    return 200, {"ok": True}


def approve_draft(folders: Folders, name: str, skill_path: str) -> tuple[int, dict]:
    path = to_host_path(skill_path or "", folders)
    if path is None or not is_under(folders.skills, path):
        return 400, {"error": "Invalid skill path"}
    if not path.is_file():
        return 404, {"error": "Skill file not found"}
    if not _real_inside(folders.skills, path):
        return 400, {"error": "This skill is a link; approve it where it lives."}
    data, body = parse_frontmatter(read_text(path))
    if data.get("status") != "draft":
        return 400, {"error": "Skill is not a draft"}
    del data["status"]
    _write_atomic(path, dump_frontmatter(data, body))
    return 200, {"ok": True, "name": name}


def reject_draft(db, folders: Folders, skill_path: str, reason: str) -> tuple[int, dict]:
    path = to_host_path(skill_path or "", folders)
    if path is None or not is_under(folders.skills, path):
        return 400, {"error": "Invalid skill path"}
    folder = Path(os.path.abspath(path)).parent
    if folder == folders.skills or not folder.exists():
        return 400, {"error": "Invalid skill path"}
    db.execute("INSERT INTO skill_rejections(name, skill_path, reason, rejected_at) VALUES (?,?,?,?)",
               (folder.name, str(path), reason or "", _now()))
    db.commit()
    folder.unlink() if folder.is_symlink() else _shutil.rmtree(folder)
    return 200, {"ok": True}


def quarantine_dangerous(cfg: Config, folders: Folders, db) -> list[str]:
    """Dangerous, untrusted user skills move to quarantine."""
    trusted = set(trust_keys(cfg, db))
    moved = []
    for folder in skill_dirs(folders.skills):
        try:
            verdict = scan(read_text(folder / "SKILL.md")).verdict
        except OSError:
            continue
        if verdict != "dangerous" or f"user:{folder.name}" in trusted:
            continue
        dest = folders.quarantine / folder.name
        try:
            if dest.exists() or dest.is_symlink():
                dest.unlink() if dest.is_symlink() else _shutil.rmtree(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            _shutil.move(str(folder), str(dest))
            moved.append(folder.name)
        except OSError:
            continue
    return moved


def trust(cfg: Config, folders: Folders, db, key: str, action: str) -> tuple[int, dict]:
    if not isinstance(key, str) or not key:
        return 400, {"error": "skillKey is required"}
    if action not in ("trust", "untrust"):
        return 400, {"error": "action must be 'trust' or 'untrust'"}
    if action == "untrust":
        db.execute("DELETE FROM skill_trust WHERE skill_key = ?", (key,))
        db.commit()
        return 200, {"success": True, "skillKey": key, "action": action}
    db.execute("INSERT OR REPLACE INTO skill_trust(skill_key) VALUES (?)", (key,))
    db.commit()
    skill_id = key[key.find(":") + 1:]
    src = folders.quarantine / skill_id
    if not skill_id or "/" in skill_id or ".." in skill_id or not (src / "SKILL.md").is_file():
        return 200, {"success": True, "skillKey": key, "action": action, "restored": False}
    dest = folders.skills / skill_id
    if dest.exists():
        return 200, {"success": False, "skillKey": key, "action": action, "restored": False,
                     "error": f'A skill named "{skill_id}" already exists in {folders.skills}'}
    _shutil.move(str(src), str(dest))
    return 200, {"success": True, "skillKey": key, "action": action, "restored": True}


def bump_usage(db, name: str, field: str) -> None:
    when = {"view_count": "last_viewed_at", "use_count": "last_used_at", "patch_count": "last_patched_at"}[field]
    now = _now()
    db.execute(f"INSERT INTO skill_usage(skill_name, {field}, {when}) VALUES (?, 1, ?) "
               f"ON CONFLICT(skill_name) DO UPDATE SET {field} = {field} + 1, {when} = ?", (name, now, now))
    db.commit()


def toggle_pin(db, name: str) -> int:
    db.execute("INSERT INTO skill_usage(skill_name, pinned) VALUES (?, 1) ON CONFLICT(skill_name) DO UPDATE SET "
               "pinned = CASE WHEN pinned = 0 THEN 1 ELSE 0 END", (name,))
    db.commit()
    return db.execute("SELECT pinned FROM skill_usage WHERE skill_name = ?", (name,)).fetchone()[0]


def absorb(db, name: str, into: str) -> None:
    db.execute("INSERT INTO skill_usage(skill_name, absorbed_into) VALUES (?, ?) ON CONFLICT(skill_name) DO UPDATE "
               "SET absorbed_into = ?", (name, into, into))
    db.commit()
