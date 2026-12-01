"""NOVA's own skills, shipped in `config/skills/`. They are installed through the skills write path
(`skills.manage`), so the security scan runs on every file; nothing is copied into the skills folder directly.
An existing skill is only replaced when `update` is asked for, and nothing is ever deleted."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import skills
from .config import REPO_ROOT, Config
from .skillscan import format_report
from .store import open_db

BUNDLED_DIR = REPO_ROOT / "config" / "skills"
PROVENANCE = "nova"
MODULE_OF = {"home-control": "home", "kitchen-meals": "kitchen"}  # skills that only make sense with their module
REVIEW_SKILL = "self-improvement-review"
MANAGED = {"status", "provenance", "execution_stats"}  # frontmatter keys NOVA's write path or telemetry changes


@dataclass(frozen=True)
class Outcome:
    name: str
    state: str  # installed | kept | updated | skipped
    detail: str = ""
    failed: bool = False  # skipped because the scan or a write refused it, not by choice

    def line(self) -> str:
        return f"{self.state:9} {self.name}" + (f"  ({self.detail})" if self.detail else "")


def names() -> list[str]:
    if not BUNDLED_DIR.is_dir():
        return []
    return sorted(d.name for d in BUNDLED_DIR.iterdir() if (d / "SKILL.md").is_file())


def read(name: str) -> tuple[str, dict[str, str]]:
    """A bundled skill: its SKILL.md text and its other files (scripts/...) by relative path."""
    folder = BUNDLED_DIR / name
    extra = {p.relative_to(folder).as_posix(): p.read_text(encoding="utf-8")
             for p in sorted(folder.rglob("*")) if p.is_file() and p != folder / "SKILL.md"}
    return (folder / "SKILL.md").read_text(encoding="utf-8"), extra


def where(folders: skills.Folders, name: str) -> str:
    """installed | archived | quarantined | missing."""
    if skills.find_skill(folders, name):
        return "installed"
    if skills.find_skill(folders, name, include_archived=True):
        return "archived"
    if (folders.quarantine / name).exists():
        return "quarantined"
    return "missing"


def needed(cfg: Config) -> list[str]:
    """The bundled skills NOVA's own code expects: the chores', the review skill, and the modules' that are on."""
    wanted = {c["skill"] for c in cfg.chores} | {REVIEW_SKILL}
    wanted |= {skill for skill, module in MODULE_OF.items() if getattr(cfg, f"{module}_enabled")}
    return sorted(wanted & set(names()))


def missing(cfg: Config) -> list[str]:
    folders = skills.Folders.from_config(cfg)
    return [n for n in needed(cfg) if where(folders, n) != "installed"]


def _blocked(text: str, extra: dict[str, str]) -> str | None:
    """The security scan's report when any file of the skill is dangerous."""
    for content in (text, *extra.values()):
        result = skills.scan(content)
        if result.verdict == "dangerous":
            return " ".join(format_report(result).splitlines()[1].split())  # the worst finding
    return None


def _same(folder: Path, text: str, extra: dict[str, str]) -> bool:
    """Is the installed copy already this bundled one (ignoring what NOVA's write path and telemetry add)?"""
    have, have_body = skills.parse_frontmatter(skills.read_text(folder / "SKILL.md"))
    want, want_body = skills.parse_frontmatter(text)
    if have_body != want_body or any(have.get(k) != v for k, v in want.items() if k not in MANAGED):
        return False
    return all((folder / rel).is_file() and skills.read_text(folder / rel) == body for rel, body in extra.items())


def _error(answer: dict) -> str:
    return str(answer.get("error") or "refused").splitlines()[0]


def _write(cfg: Config, folders: skills.Folders, db, name: str, text: str, extra: dict[str, str],
           action: str) -> str | None:
    """create or edit through the skills write path, then the other files, then approve the draft it leaves.
    An error line, or None."""
    status, answer = skills.manage(cfg, folders, db, action, {"name": name, "content": text}, PROVENANCE)
    if status != 200:
        return _error(answer)
    for rel, body in extra.items():
        status, wrote = skills.manage(cfg, folders, db, "write_file",
                                      {"name": name, "file_path": rel, "file_content": body}, PROVENANCE)
        if status != 200:
            return f"{rel}: {_error(wrote)}"
    status, approved = skills.approve_draft(folders, name, answer["path"])
    return None if status == 200 else _error(approved)


def install_one(cfg: Config, folders: skills.Folders, db, name: str, *, update: bool = False,
                modules_on: frozenset[str] | None = None) -> Outcome:
    module = MODULE_OF.get(name)
    if module and module not in (modules_on if modules_on is not None
                                 else {m for m in MODULE_OF.values() if getattr(cfg, f"{m}_enabled")}):
        return Outcome(name, "skipped", f"the {module} module is off")
    text, extra = read(name)
    state = where(folders, name)
    if state in ("archived", "quarantined"):
        return Outcome(name, "skipped", f"{state}; restore it from the Skills page instead")
    folder = skills.find_skill(folders, name)
    if folder is not None and skills.parse_frontmatter(skills.read_text(folder / "SKILL.md"))[0].get("status") == "draft":
        if _same(folder, text, extra):  # a partial run left it: finish it
            status, answer = skills.approve_draft(folders, name, str(folder / "SKILL.md"))
            return (Outcome(name, "updated", "approved the draft an earlier run left") if status == 200
                    else Outcome(name, "skipped", f"left as draft ({_error(answer)})", failed=True))
        if not update:
            return Outcome(name, "skipped", "left as draft (differs from the bundled copy; use --update)", failed=True)
    if folder is not None and not update:
        return Outcome(name, "kept")
    if folder is not None and _same(folder, text, extra):
        return Outcome(name, "kept", "up to date")
    if report := _blocked(text, extra):
        return Outcome(name, "skipped", f"security scan: {report}", failed=True)
    if folder is not None:
        old = skills.parse_frontmatter(skills.read_text(folder / "SKILL.md"))[0]
        data, body = skills.parse_frontmatter(text)
        if "execution_stats" in old:  # the usage history stays
            data["execution_stats"] = old["execution_stats"]
        problem = _write(cfg, folders, db, name, skills.dump_frontmatter(data, body), extra, "edit")
        return Outcome(name, "skipped", f"left as draft ({problem})", failed=True) if problem else Outcome(name, "updated")
    problem = _write(cfg, folders, db, name, text, extra, "create")
    return Outcome(name, "skipped", f"left as draft ({problem})", failed=True) if problem else Outcome(name, "installed")


def install(cfg: Config, wanted: list[str] | None = None, *, update: bool = False,
            modules_on: frozenset[str] | None = None) -> list[Outcome]:
    """Install the bundled skills (all, or `wanted`) that the user's skills folder does not have yet.
    `modules_on`: the modules to treat as on (default: the ones enabled in `cfg`)."""
    folders = skills.Folders.from_config(cfg)
    db = open_db(cfg.db_path)
    try:
        return [install_one(cfg, folders, db, n, update=update, modules_on=modules_on) for n in wanted or names()]
    finally:
        db.close()


def listing(cfg: Config) -> list[str]:
    """`nova skills`: each bundled skill and whether it is installed."""
    folders = skills.Folders.from_config(cfg)
    return [f"{name:26} {where(folders, name)}"
            + (f" ({MODULE_OF[name]} module off)" if name in MODULE_OF and not getattr(cfg, f"{MODULE_OF[name]}_enabled")
               else "") for name in names()]
