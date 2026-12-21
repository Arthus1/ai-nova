"""Projects: several git repos that form one system, changed together by one run.

A project lists its repos (each with a role, a base branch and optional test / setup commands).
A run on a project works in a *change*: one folder holding a git worktree per repo on the branch
`nova/<change-id>` (or, in place, links to the user's own checkouts). NOVA tests each repo afterwards,
and Merge all fast-forwards every base branch, or none of them.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

GIT_TIMEOUT_S = 60
_REPO_NAME = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,39}$")
OPEN_CHANGES = "This project has open changes. Merge or discard them first."


class ProjectError(ValueError):
    """Shown to the owner as is."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class Repo:
    path: str
    name: str
    role: str
    base: str
    test: str
    setup: str


@dataclass
class Project:
    id: str
    name: str
    notes: str
    repos: list[Repo]


def git(cwd: Path | str, *args: str, timeout: float = GIT_TIMEOUT_S) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=timeout,
                              env=env, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(["git", *args], 1, "", str(exc))


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _repo(raw: object) -> Repo:
    if not isinstance(raw, dict):
        raise ProjectError("each repo needs at least a path")
    path = _text(raw.get("path"))
    if not path:
        raise ProjectError("each repo needs a path")
    folder = Path(path).expanduser()
    missing = not folder.exists()
    if missing and not folder.is_absolute():
        raise ProjectError(f"{path} does not exist; give the full path to create it")
    top = git(folder, "rev-parse", "--show-toplevel") if folder.is_dir() else None
    if not missing and (top is None or top.returncode != 0 or Path(top.stdout.strip()).resolve() != folder.resolve()):
        raise ProjectError(f"{path} is not a git repo (give the folder that holds .git)")
    name = _text(raw.get("name")) or folder.name
    if not _REPO_NAME.match(name):
        raise ProjectError(f"{name!r} cannot be a repo name: use letters, digits, '.', '_' or '-'")
    base = _text(raw.get("base"))
    if missing:  # save_project creates it, once the whole project is known to be good
        base = base or git(folder.anchor, "config", "init.defaultBranch").stdout.strip() or "main"
        # "HEAD" and "@" mean the current commit to git; the check refuses the rest, also "-x"
        if base in ("HEAD", "@") or git(folder.anchor, "check-ref-format", "--branch", base).returncode != 0:
            raise ProjectError(f"{name}: {base!r} cannot be a branch name")
    elif not base:
        current = git(folder, "symbolic-ref", "--short", "HEAD")
        if current.returncode != 0:
            raise ProjectError(f"{name}: the checkout is not on a branch; give a base branch")
        base = current.stdout.strip()
    if not missing and git(folder, "rev-parse", "--verify", "--quiet", f"refs/heads/{base}").returncode != 0:
        raise ProjectError(f"{name}: there is no branch {base}")
    return Repo(path=str(folder), name=name, role=_text(raw.get("role")), base=base,
                test=_text(raw.get("test")), setup=_text(raw.get("setup")))


def _create_missing(repos: list[dict]) -> None:
    """Make each folder that does not exist a new repo, or none of them. The empty first commit makes the
    base branch real: a run's worktree cannot start from a branch without one."""
    missing = [(Path(r["path"]), r["base"]) for r in repos if not Path(r["path"]).exists()]
    if len({folder.resolve() for folder, _ in missing}) != len(missing):
        raise ProjectError("the same new folder is listed twice")
    made: list[Path] = []
    # A folder before the ones inside it: making the inner one first would make the outer one a plain folder.
    for folder, base in sorted(missing, key=lambda m: len(m[0].resolve().parts)):
        try:
            folder.mkdir(parents=True)
            made.append(folder)
            done = git(folder, "init", "-q", "-b", base)
            if done.returncode == 0:
                done = git(folder, "-c", "user.name=NOVA", "-c", "user.email=nova@localhost", "commit", "-q",
                           "--no-gpg-sign", "--allow-empty", "-m", "Start")
            why = done.stderr.strip() if done.returncode != 0 else None
        except OSError as exc:
            why = exc.strerror or str(exc)
        if why is not None:
            for path in made:
                shutil.rmtree(path, ignore_errors=True)
            raise ProjectError(f"could not create {folder} as a git repo: {why}")


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "project"


def _from_row(row: sqlite3.Row | None) -> Project | None:
    if row is None:
        return None
    return Project(id=row["id"], name=row["name"], notes=row["notes"],
                   repos=[Repo(**r) for r in json.loads(row["repos"])])


def list_projects(db: sqlite3.Connection) -> list[Project]:
    return [_from_row(r) for r in db.execute("SELECT * FROM projects ORDER BY name")]  # type: ignore[misc]


def get_project(db: sqlite3.Connection, project_id: str) -> Project | None:
    return _from_row(db.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone())


def validate(data: dict) -> dict:
    """Check a project as given (a few quick git calls per repo); returns it in stored form.
    A repo folder that does not exist is fine: saving the project creates it."""
    name = _text(data.get("name"))
    if not name:
        raise ProjectError("a project needs a name")
    raw_repos = data.get("repos")
    if not isinstance(raw_repos, list) or not raw_repos:
        raise ProjectError("a project needs at least one repo")
    repos = [_repo(r) for r in raw_repos]
    names = [r.name for r in repos]
    if len(set(names)) != len(names):
        raise ProjectError("two repos have the same name; give one a different name")
    notes = data.get("notes") if isinstance(data.get("notes"), str) else ""
    return {"name": name, "notes": notes, "repos": [asdict(r) for r in repos]}


def save_project(db: sqlite3.Connection, data: dict, project_id: str | None = None) -> Project:
    data = validate(data)
    name, notes = data["name"], data["notes"]
    stored = json.dumps(data["repos"])
    if project_id is not None:
        if get_project(db, project_id) is None:
            raise ProjectError("no such project", 404)
        _create_missing(data["repos"])
        db.execute("UPDATE projects SET name = ?, notes = ?, repos = ? WHERE id = ?", (name, notes, stored, project_id))
    else:
        _create_missing(data["repos"])
        base = project_id = _slug(name)
        n = 1
        while get_project(db, project_id) is not None:
            n += 1
            project_id = f"{base}-{n}"
        db.execute("INSERT INTO projects(id, name, notes, repos) VALUES (?,?,?,?)", (project_id, name, notes, stored))
    db.commit()
    return get_project(db, project_id)  # type: ignore[return-value]


def delete_project(db: sqlite3.Connection, project_id: str) -> None:
    if db.execute("SELECT 1 FROM changes WHERE project_id = ? AND state = 'open'", (project_id,)).fetchone():
        raise ProjectError(OPEN_CHANGES, 409)
    db.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    db.commit()


def project_json(project: Project) -> dict:
    return {"id": project.id, "name": project.name, "notes": project.notes,
            "repos": [asdict(r) for r in project.repos]}


# -- changes -----------------------------------------------------------------------

DIFF_CAP = 400 * 1024
SETUP_TIMEOUT_S = 600
TEST_TIMEOUT_S = 900
TAIL_LINES = 60
BUSY = "A run is still working on this change. Wait for it, or stop it."


@dataclass
class Change:
    id: str
    project_id: str
    folder: Path
    in_place: bool
    state: str
    repos: dict
    tests: dict
    created_at: str
    closed_at: str | None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def open_change(db: sqlite3.Connection, cfg, project: Project, change_id: str, in_place: bool) -> Change:
    folder = cfg.data_dir / "projects" / project.id / change_id
    db.execute("INSERT INTO changes(id, project_id, folder, in_place) VALUES (?,?,?,?)",
               (change_id, project.id, str(folder), int(in_place)))
    db.commit()
    return get_change(db, change_id)  # type: ignore[return-value]


def get_change(db: sqlite3.Connection, change_id: str) -> Change | None:
    row = db.execute("SELECT * FROM changes WHERE id = ?", (change_id,)).fetchone()
    if row is None:
        return None
    return Change(id=row["id"], project_id=row["project_id"], folder=Path(row["folder"]),
                  in_place=bool(row["in_place"]), state=row["state"], repos=json.loads(row["repos"]),
                  tests=json.loads(row["tests"]), created_at=row["created_at"], closed_at=row["closed_at"])


def _store(db: sqlite3.Connection, change: Change, **fields) -> None:
    sets = ", ".join(f"{k} = ?" for k in fields)
    values = [json.dumps(v) if isinstance(v, dict) else v for v in fields.values()]
    db.execute(f"UPDATE changes SET {sets} WHERE id = ?", (*values, change.id))
    db.commit()


def _tail(text: str) -> str:
    return "\n".join(text.rstrip().splitlines()[-TAIL_LINES:])


def _shell(command: str, cwd: Path, timeout: float) -> tuple[int, str]:
    try:
        done = subprocess.run(["bash", "-c", command], cwd=cwd, capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, check=False)
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        return 124, _tail(out + f"\n(stopped after {int(timeout)} s)")
    except OSError as exc:
        return 127, str(exc)
    return done.returncode, _tail(done.stdout + done.stderr)


def _branch(change: Change) -> str:
    return f"nova/{change.id}"


def context_text(project: Project, in_place: bool = False) -> str:
    lines = [f"# Project: {project.name}", "",
             "You are working on several repos that form one system. Each folder here is a separate git repo.", "",
             "## How the parts fit together", "", project.notes.strip() or "(no notes)", "", "## Repos", ""]
    for r in project.repos:
        test = f"tests: `{r.test}`" if r.test else "no test command"
        lines.append(f"- `{r.name}/` — {r.role or 'no role given'}. Base branch `{r.base}`; {test}.")
    lines += ["", "## Rules", ""]
    if in_place:
        lines += ["- These folders are the owner's own checkouts. Change only what the task asks for.",
                  "- Don't commit, push or switch branches unless the task says so."]
    else:
        lines += ["- Change every repo the task needs, and keep the parts consistent with each other.",
                  "- Commit in each repo you change, with the same message.",
                  "- Run each changed repo's test command before you finish.",
                  "- Don't push, and don't switch branches."]
    return "\n".join(lines) + "\n"


def _remove(change: Change, repos: list[Repo]) -> None:
    for r in repos:
        path = change.folder / r.name
        if not change.in_place:
            git(r.path, "worktree", "remove", "--force", str(path))
            git(r.path, "branch", "-D", _branch(change))
            git(r.path, "worktree", "prune")
    if change.folder.is_symlink() or change.folder.is_file():
        change.folder.unlink()
    elif change.folder.exists():
        shutil.rmtree(change.folder, ignore_errors=True)


def prepare(db: sqlite3.Connection, change: Change, project: Project) -> list[str]:
    """Make the change's folder: a worktree per repo (or links, in place), setup, context files."""
    notes: list[str] = []
    made: list[Repo] = []
    record: dict = {}
    change.folder.mkdir(parents=True, exist_ok=True)
    try:
        for r in project.repos:
            target = change.folder / r.name
            if change.in_place:
                target.symlink_to(r.path, target_is_directory=True)
                record[r.name] = {"base": r.base, "start": None, "branch": None}
                continue
            added = git(r.path, "worktree", "add", "-q", "-b", _branch(change), str(target), r.base)
            if added.returncode != 0:
                raise ProjectError(f"{r.name}: could not make a worktree from {r.base}: "
                                   f"{added.stderr.strip() or added.stdout.strip()}")
            made.append(r)
            start = git(target, "rev-parse", "HEAD").stdout.strip()
            record[r.name] = {"base": r.base, "start": start, "branch": _branch(change)}
            if r.setup:
                code, tail = _shell(r.setup, target, SETUP_TIMEOUT_S)
                if code != 0:
                    raise ProjectError(f"{r.name}: the setup command failed (exit {code}):\n{tail}")
                notes.append(f"{r.name}: setup done")
        text = context_text(project, change.in_place)
        for name in ("CLAUDE.md", "AGENTS.md"):
            (change.folder / name).write_text(text, encoding="utf-8")
    except ProjectError:
        _remove(change, made)
        raise
    _store(db, change, repos=record)
    change.repos = record
    where = "your checkouts, in place" if change.in_place else f"fresh worktrees on {_branch(change)}"
    return [f"Working in {len(project.repos)} repos: {where}.", *notes]


def _worktrees(change: Change, project: Project) -> list[tuple[Repo, Path]]:
    return [(r, change.folder / r.name) for r in project.repos
            if r.name in change.repos and (change.folder / r.name).is_dir()]


def wrap_up(db: sqlite3.Connection, change: Change, project: Project, prompt: str, run_tests: bool) -> list[str]:
    """After a run: commit what the agent left uncommitted, then run each repo's tests."""
    if change.in_place:
        return []
    notes: list[str] = []
    first = (prompt.strip().splitlines() or ["changes"])[0][:72]
    for r, path in _worktrees(change, project):
        if git(path, "status", "--porcelain").stdout.strip():
            git(path, "add", "-A")
            done = git(path, "-c", "user.name=NOVA", "-c", "user.email=nova@localhost", "commit", "-q",
                       "-m", f"NOVA {change.id}: {first}")
            notes.append(f"{r.name}: committed what the agent left uncommitted" if done.returncode == 0
                         else f"{r.name}: could not commit the leftovers: {done.stderr.strip()}")
    if run_tests:
        tests = dict(change.tests)
        for r, path in _worktrees(change, project):
            if not r.test:
                continue
            code, tail = _shell(r.test, path, TEST_TIMEOUT_S)
            tests[r.name] = {"code": code, "tail": tail, "at": _now()}
            notes.append(f"{r.name}: tests passed" if code == 0 else f"{r.name}: tests failed (exit {code})")
        _store(db, change, tests=tests)
        change.tests = tests
    return notes


def heads(change: Change, project: Project) -> dict[str, str]:
    """Each worktree's commit now: what a run starts from (see `record_turn`)."""
    if change.in_place:
        return {}
    found = {}
    for r, path in _worktrees(change, project):
        head = git(path, "rev-parse", "HEAD")
        if head.returncode == 0 and head.stdout.strip():
            found[r.name] = head.stdout.strip()
    return found


def record_turn(db: sqlite3.Connection, change: Change, project: Project, run_id: str, before: dict[str, str]) -> None:
    """After a run's wrap-up: per repo the commits this one run added (from `before` to now) and the
    files they touch, kept with the change so each message of a conversation can show its own diff."""
    change = get_change(db, change.id) or change  # as stored now: another run of this change may have recorded its own
    now = heads(change, project)
    record = {name: dict(info) for name, info in change.repos.items()}
    bases = {r.name: f"refs/heads/{r.base}" for r in project.repos}
    for name, start in before.items():
        end = now.get(name)
        if not end or end == start or name not in record:
            continue
        path = str(change.folder / name)
        turn = {"from": start, "to": end}
        # the base moved under the branch during the run (rebase or merge): remember where it went
        old = git(path, "merge-base", start, bases.get(name, ""))
        new = git(path, "merge-base", end, bases.get(name, ""))
        if old.returncode == 0 and new.returncode == 0 and new.stdout.strip() != old.stdout.strip():
            turn["onto"] = new.stdout.strip()
        turn["files"] = _numstat(path, _turn_left(path, turn), end, "..")
        turns = dict(record[name].get("turns") or {})
        turns[run_id] = turn
        record[name]["turns"] = turns
    if record != change.repos:
        _store(db, change, repos=record)


def _turn_left(path, turn: dict) -> str:
    """What to diff a turn from: where the branch started, or, when the run moved it onto a newer base,
    the branch as it was before the run replayed on that base, so the base's own commits do not show."""
    if turn.get("onto"):
        tree = git(path, "merge-tree", "--write-tree", turn["onto"], turn["from"])
        if tree.returncode == 0 and tree.stdout.strip():
            return tree.stdout.splitlines()[0].strip()
    return turn["from"]


def _numstat(path: str, start: str, branch: str, dots: str = "...") -> list[dict]:
    spans = [f"{start}{dots}{branch}"] if dots == "..." else [start, branch]  # a tree id has no range form
    out = git(path, "-c", "core.quotePath=false", "diff", "--numstat", *spans).stdout
    files = []
    for line in out.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3:
            added, removed, name = parts
            files.append({"path": name, "added": int(added) if added.isdigit() else 0,
                          "removed": int(removed) if removed.isdigit() else 0})
    return files


def _live(change: Change, r: Repo) -> dict:
    info = change.repos.get(r.name) or {}
    if change.in_place or not info.get("start"):
        return {"ahead": 0, "files": []}
    if "final" in info:
        return info["final"]
    count = git(r.path, "rev-list", "--count", f"{info['start']}..{_branch(change)}")
    ahead = int(count.stdout.strip()) if count.returncode == 0 and count.stdout.strip().isdigit() else 0
    return {"ahead": ahead, "files": _numstat(r.path, info["start"], _branch(change)) if ahead else []}


def status(change: Change, project: Project) -> dict:
    repos = []
    for r in project.repos:
        if r.name not in change.repos:
            continue
        turns = {run_id: turn["files"] for run_id, turn in ((change.repos[r.name].get("turns")) or {}).items()}
        repos.append({"name": r.name, "role": r.role, "base": r.base, **_live(change, r),
                      "test": change.tests.get(r.name), "has_test": bool(r.test), "turns": turns})
    return {"id": change.id, "project": project.id, "state": change.state, "in_place": change.in_place,
            "repos": repos}


def empty(change: Change, project: Project | None) -> bool:
    """An open change with nothing to keep: no commits on its branches and no uncommitted files in its
    worktrees (or it worked in place, where Merge all has nothing to merge). Clean-up may discard it."""
    if change.state != "open":
        return False
    if change.in_place:
        return True
    if project is None:
        return False
    for r in project.repos:
        if r.name not in change.repos:
            continue
        if _live(change, r)["ahead"] > 0:
            return False
        path = change.folder / r.name
        if path.is_dir():
            dirty = git(path, "status", "--porcelain")
            if dirty.returncode != 0 or dirty.stdout.strip():
                return False
    return True


def diff(change: Change, name: str, run_id: str = "", repo_path: str = "") -> tuple[str, bool]:
    """The repo's whole diff of the change, or with `run_id` only what that one run added. A run's diff
    is read from the repo itself (`repo_path`) once the worktree is gone: the commits outlive a merge."""
    info = change.repos.get(name) or {}
    if run_id:
        turn = (info.get("turns") or {}).get(run_id)
        path = change.folder / name if (change.folder / name).is_dir() else Path(repo_path) if repo_path else None
        if not turn or path is None:
            return "", False
        out = git(path, "-c", "core.quotePath=false", "diff", "--no-color",
                  _turn_left(path, turn), turn["to"]).stdout
    else:
        if change.in_place or not info.get("start") or not (change.folder / name).is_dir():
            return "", False
        out = git(change.folder / name, "-c", "core.quotePath=false", "diff", "--no-color",
                  f"{info['start']}...{_branch(change)}").stdout
    raw = out.encode()
    if len(raw) <= DIFF_CAP:
        return out, False
    return raw[:DIFF_CAP].decode(errors="ignore"), True


def _close(db: sqlite3.Connection, change: Change, project: Project, state: str) -> None:
    record = {name: dict(info) for name, info in change.repos.items()}
    for r in project.repos:
        if r.name in record:
            record[r.name]["final"] = _live(change, r)
    _remove(change, [r for r in project.repos if r.name in change.repos])
    _store(db, change, repos=record, state=state, closed_at=_now())
    change.repos, change.state = record, state


def _open_or_refuse(change: Change) -> None:
    if change.state != "open":
        raise ProjectError(f"This change is already {change.state}.", 409)


def merge_all(db: sqlite3.Connection, change: Change, project: Project, anyway: bool) -> list[str]:
    """Fast-forward every changed repo's base branch, or none of them."""
    _open_or_refuse(change)
    if change.in_place:
        raise ProjectError("This run worked in your checkouts: there is nothing to merge.", 409)
    changed = [r for r in project.repos if r.name in change.repos and _live(change, r)["ahead"] > 0]
    failed = [name for name, t in change.tests.items() if t.get("code") not in (0, None)]
    if failed and not anyway:
        raise ProjectError(f"Tests failed in {', '.join(failed)}. Merge anyway?", 412)
    plan = []
    for r in changed:
        branch = _branch(change)
        if git(r.path, "rev-parse", "--verify", "--quiet", f"refs/heads/{r.base}").returncode != 0:
            raise ProjectError(f"{r.name}: the branch {r.base} is gone.", 409)
        if git(r.path, "merge-base", "--is-ancestor", r.base, branch).returncode != 0:
            raise ProjectError(f'{r.name}: {r.base} has moved on since this run started. Reply to the run with '
                               f'"Rebase onto {r.base} and fix conflicts", then merge again.', 409)
        here = git(r.path, "symbolic-ref", "--short", "HEAD").stdout.strip() == r.base
        if here and git(r.path, "status", "--porcelain", "--untracked-files=no").stdout.strip():
            raise ProjectError(f"{r.name}: your checkout of {r.base} has uncommitted changes. "
                               "Commit or stash them, then merge again.", 409)
        old = git(r.path, "rev-parse", r.base).stdout.strip()
        new = git(r.path, "rev-parse", branch).stdout.strip()
        plan.append((r, here, old, new))
    done: list[tuple[Repo, bool, str, str]] = []
    for r, here, old, new in plan:
        moved = (git(r.path, "merge", "--ff-only", "-q", _branch(change)) if here
                 else git(r.path, "update-ref", f"refs/heads/{r.base}", new, old))
        if moved.returncode != 0:
            for d, d_here, d_old, d_new in reversed(done):
                if d_here:
                    git(d.path, "reset", "-q", "--keep", d_old)
                else:
                    git(d.path, "update-ref", f"refs/heads/{d.base}", d_old, d_new)
            why = (moved.stderr.strip() or moved.stdout.strip()).splitlines()
            back = ", ".join(d.name for d, *_ in done)
            raise ProjectError(f"{r.name}: the merge failed ({why[-1] if why else 'unknown reason'}). Nothing was "
                               "merged" + (f"; {back} {'was' if len(done) == 1 else 'were'} put back." if done
                                           else "."), 409)
        done.append((r, here, old, new))
    _close(db, change, project, "merged")
    return [r.name for r, *_ in done]


def discard(db: sqlite3.Connection, change: Change, project: Project) -> None:
    _open_or_refuse(change)
    _close(db, change, project, "discarded")
