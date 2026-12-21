"""Projects: several git repos worked on as one change. Real git in tmp_path, never the owner's repos."""

import subprocess
from pathlib import Path

import pytest

from nova import projects
from nova.projects import ProjectError
from nova.store import open_db


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def repo(tmp_path: Path, name: str, branch: str = "main") -> str:
    path = tmp_path / "repos" / name
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", branch)
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "user.name", "Test")
    (path / "README.md").write_text(f"# {name}\n")
    git(path, "add", "README.md")
    git(path, "commit", "-q", "-m", "start")
    return str(path)


@pytest.fixture
def db(tmp_path):
    return open_db(tmp_path / "nova.db")


@pytest.fixture
def two(tmp_path):
    return repo(tmp_path, "cli"), repo(tmp_path, "api")


def telemetry(cli, api, **extra):
    return {"name": "Telemetry", "notes": "CLI posts JSON to the API",
            "repos": [{"path": cli, "role": "CLI"}, {"path": api, "role": "API", "test": "true"}], **extra}


# -- Task 1: the project store -------------------------------------------------

def test_save_and_read_a_project(db, two):
    cli, api = two
    project = projects.save_project(db, telemetry(cli, api))
    assert project.id == "telemetry"
    assert [r.name for r in project.repos] == ["cli", "api"]
    assert [r.base for r in project.repos] == ["main", "main"]
    assert project.repos[1].test == "true" and project.repos[0].test == ""
    assert projects.get_project(db, "telemetry") == project
    assert [p.id for p in projects.list_projects(db)] == ["telemetry"]
    assert projects.project_json(project)["repos"][0] == {
        "path": cli, "name": "cli", "role": "CLI", "base": "main", "test": "", "setup": ""}


def test_validation(db, two, tmp_path):
    cli, api = two
    plain = tmp_path / "plain"
    plain.mkdir()
    (Path(cli) / "sub").mkdir()
    cases = [
        ({"name": "", "repos": [{"path": cli}]}, "name"),
        ({"name": "X", "repos": []}, "at least one repo"),
        ({"name": "X", "repos": [{"path": str(plain)}]}, "not a git repo"),
        ({"name": "X", "repos": [{"path": str(Path(cli) / "sub")}]}, "not a git repo"),
        ({"name": "X", "repos": [{"path": cli, "base": "nope"}]}, "no branch nope"),
        ({"name": "X", "repos": [{"path": cli, "name": "a"}, {"path": api, "name": "a"}]}, "same name"),
        ({"name": "X", "repos": [{"path": cli, "name": "a/b"}]}, "name"),
    ]
    for data, text in cases:
        with pytest.raises(ProjectError, match=text):
            projects.save_project(db, data)
    assert projects.list_projects(db) == []


def test_a_missing_folder_becomes_an_empty_repo_a_run_can_work_in(db, tmp_path, cfg):
    folder = tmp_path / "new" / "lacuenta"
    project = projects.save_project(db, {"name": "La cuenta", "repos": [{"path": str(folder), "base": "trunk"}]})
    assert (project.repos[0].name, project.repos[0].base) == ("lacuenta", "trunk")
    assert git(folder, "symbolic-ref", "--short", "HEAD") == "trunk"
    assert git(folder, "ls-files") == "" and git(folder, "rev-list", "--count", "HEAD") == "1"
    change = projects.open_change(db, cfg, project, "r-1", in_place=False)
    projects.prepare(db, change, project)
    assert git(change.folder / "lacuenta", "symbolic-ref", "--short", "HEAD") == "nova/r-1"


def test_a_missing_folder_without_a_base_gets_the_default_branch(db, tmp_path):
    folder = tmp_path / "fresh"
    project = projects.save_project(db, {"name": "Fresh", "repos": [{"path": str(folder)}]})
    assert project.repos[0].base == git(folder, "symbolic-ref", "--short", "HEAD") == "main"


def test_a_new_folder_inside_another_new_one_works_in_either_order(db, tmp_path):
    for top, order in (("a", ("app/api", "app")), ("b", ("app", "app/api"))):
        paths = [tmp_path / top / name for name in order]
        projects.save_project(db, {"name": top, "repos": [{"path": str(p)} for p in paths]})
        for path in paths:
            assert Path(git(path, "rev-parse", "--show-toplevel")) == path
            assert git(path, "rev-list", "--count", "main") == "1"


def test_a_refused_project_leaves_no_folder_behind(db, two, tmp_path):
    cli, _ = two
    fresh = {"path": str(tmp_path / "fresh")}
    cases = [
        ([fresh, {"path": cli, "base": "nope"}], None, "no branch nope"),
        ([fresh, {"path": cli, "name": "fresh"}], None, "same name"),
        ([fresh], "nope", "no such project"),
        ([fresh, {"path": str(tmp_path / "other"), "base": "bad..name"}], None, "cannot be a branch name"),
        ([fresh, {"path": str(tmp_path / "other"), "base": "-x"}], None, "cannot be a branch name"),
        ([fresh, {"path": str(tmp_path / "other"), "base": "HEAD"}], None, "cannot be a branch name"),
        ([fresh, {"path": str(tmp_path / "other"), "base": "@"}], None, "cannot be a branch name"),
        ([fresh, {**fresh, "name": "again", "base": "dev"}], None, "listed twice"),
        ([fresh, {"path": str(tmp_path / "x" / ".." / "fresh"), "name": "again"}], None, "listed twice"),
        ([fresh, {"path": str(Path(cli) / "README.md" / "x")}], None, "could not create"),
        ([{"path": "relative/fresh"}], None, "full path"),
    ]
    for repos, project_id, text in cases:
        with pytest.raises(ProjectError, match=text):
            projects.save_project(db, {"name": "X", "repos": repos}, project_id=project_id)
        assert not (tmp_path / "fresh").exists() and not (tmp_path / "other").exists()
    assert projects.list_projects(db) == []


def test_update_keeps_id_and_ids_are_unique(db, two):
    cli, api = two
    projects.save_project(db, telemetry(cli, api))
    second = projects.save_project(db, telemetry(cli, api))
    assert second.id == "telemetry-2"
    updated = projects.save_project(db, telemetry(cli, api, name="Telemetry stack"), project_id="telemetry")
    assert (updated.id, updated.name) == ("telemetry", "Telemetry stack")
    assert len(projects.list_projects(db)) == 2


def test_delete_refuses_with_open_changes(db, two):
    cli, api = two
    projects.save_project(db, telemetry(cli, api))
    db.execute("INSERT INTO changes(id, project_id, folder, in_place) VALUES ('r-1', 'telemetry', '/x', 0)")
    db.commit()
    with pytest.raises(ProjectError, match="This project has open changes. Merge or discard them first.") as err:
        projects.delete_project(db, "telemetry")
    assert err.value.status == 409
    db.execute("UPDATE changes SET state = 'merged'")
    db.commit()
    projects.delete_project(db, "telemetry")
    assert projects.get_project(db, "telemetry") is None


# -- Task 2: changes -----------------------------------------------------------

CID = "r-abc123"


@pytest.fixture
def proj(db, two):
    cli, api = two
    return projects.save_project(db, telemetry(cli, api))


def opened(db, cfg, project, in_place=False, cid=CID):
    return projects.open_change(db, cfg, project, cid, in_place)


def ready(db, cfg, project, in_place=False):
    change = opened(db, cfg, project, in_place)
    projects.prepare(db, change, project)
    return projects.get_change(db, change.id)


def commit_in(folder: Path, name: str, text: str):
    (folder / name).write_text(text)
    git(folder, "add", name)
    git(folder, "-c", "user.email=a@b.c", "-c", "user.name=A", "commit", "-q", "-m", f"add {name}")


def branches(path):
    return git(path, "branch", "--format=%(refname:short)").split()


def test_prepare_makes_worktrees_on_a_branch(db, cfg, proj, two):
    cli, api = two
    change = ready(db, cfg, proj)
    assert change.folder == cfg.data_dir / "projects" / "telemetry" / CID
    assert (change.folder / "cli" / "README.md").is_file() and (change.folder / "api" / "README.md").is_file()
    for path in two:
        assert f"nova/{CID}" in branches(path)
        assert git(path, "symbolic-ref", "--short", "HEAD") == "main"
        assert git(path, "status", "--porcelain") == ""
    claude = (change.folder / "CLAUDE.md").read_text()
    assert claude == (change.folder / "AGENTS.md").read_text()
    for text in ("CLI posts JSON to the API", "CLI", "API", "Commit in each repo you change", "`true`"):
        assert text in claude
    assert change.repos["cli"]["base"] == "main" and change.repos["cli"]["branch"] == f"nova/{CID}"
    assert change.repos["cli"]["start"] == git(cli, "rev-parse", "main")


def test_prepare_runs_setup(db, cfg, two):
    cli, api = two
    good = projects.save_project(db, {"name": "Good", "repos": [{"path": cli, "setup": "echo ready > .setup-ran"}]})
    change = ready(db, cfg, good)
    assert (change.folder / "cli" / ".setup-ran").read_text() == "ready\n"
    bad = projects.save_project(db, {"name": "Bad", "repos": [{"path": api, "setup": "exit 3"}]})
    change = opened(db, cfg, bad, cid="r-bad001")
    with pytest.raises(ProjectError, match="api"):
        projects.prepare(db, change, bad)
    assert not change.folder.exists()
    assert "nova/r-bad001" not in branches(api)


def test_prepare_cleans_up_when_a_repo_fails(db, cfg, proj, two):
    cli, api = two
    git(api, "branch", "-m", "main", "trunk")  # the api's base branch is gone
    change = opened(db, cfg, proj)
    with pytest.raises(ProjectError, match="main"):
        projects.prepare(db, change, proj)
    assert f"nova/{CID}" not in branches(cli)
    assert not change.folder.exists()
    assert git(cli, "worktree", "list").count("\n") == 0  # only the main checkout


def test_in_place_links_the_checkouts(db, cfg, proj, two):
    cli, _ = two
    change = ready(db, cfg, proj, in_place=True)
    assert (change.folder / "cli").is_symlink() and (change.folder / "cli").resolve() == Path(cli).resolve()
    assert f"nova/{CID}" not in branches(cli)
    assert projects.status(change, proj)["repos"][0]["ahead"] == 0


def test_wrap_up_commits_leftovers_and_runs_tests(db, cfg, proj):
    change = ready(db, cfg, proj)
    (change.folder / "cli" / "new.txt").write_text("hello\n")
    notes = projects.wrap_up(db, change, proj, prompt="Add the field\nmore words", run_tests=True)
    log = git(change.folder / "cli", "log", "-1", "--format=%s")
    assert log == f"NOVA {CID}: Add the field"
    tests = projects.get_change(db, CID).tests
    assert tests["api"]["code"] == 0 and "cli" not in tests
    assert any("api" in n and "passed" in n for n in notes)


def test_status_and_diff(db, cfg, proj):
    change = ready(db, cfg, proj)
    commit_in(change.folder / "cli", "new.txt", "hello\n")
    repos = {r["name"]: r for r in projects.status(change, proj)["repos"]}
    assert repos["cli"]["ahead"] == 1
    assert repos["cli"]["files"] == [{"path": "new.txt", "added": 1, "removed": 0}]
    assert repos["api"]["ahead"] == 0 and repos["api"]["has_test"] is True
    text, cut = projects.diff(change, "cli")
    assert "+hello" in text and cut is False


def test_each_run_keeps_its_own_diff(db, cfg, proj, two):
    cli, _ = two
    change = ready(db, cfg, proj)
    before = projects.heads(change, proj)
    assert set(before) == {"cli", "api"}
    commit_in(change.folder / "cli", "one.txt", "first\n")
    projects.record_turn(db, change, proj, "r-one", before)
    before = projects.heads(change, proj)
    commit_in(change.folder / "cli", "two.txt", "second\n")
    projects.record_turn(db, change, proj, "r-two", before)
    projects.record_turn(db, change, proj, "r-idle", projects.heads(change, proj))  # changed nothing: not kept
    change = projects.get_change(db, CID)
    repos = {r["name"]: r for r in projects.status(change, proj)["repos"]}
    assert repos["cli"]["turns"] == {"r-one": [{"path": "one.txt", "added": 1, "removed": 0}],
                                     "r-two": [{"path": "two.txt", "added": 1, "removed": 0}]}
    assert repos["api"]["turns"] == {}
    text, cut = projects.diff(change, "cli", "r-two")
    assert "+second" in text and "+first" not in text and cut is False
    assert projects.diff(change, "cli", "r-idle") == ("", False)
    whole, _ = projects.diff(change, "cli")
    assert "+first" in whole and "+second" in whole
    projects.merge_all(db, change, proj, anyway=True)  # the worktree is gone: read from the repo itself
    change = projects.get_change(db, CID)
    assert "+first" in projects.diff(change, "cli", "r-one", cli)[0]
    assert projects.status(change, proj)["repos"][0]["turns"]["r-one"]


def moved_base_turn(db, cfg, proj, two, how):
    """A run that brings a newer main in (`how`) and adds its own file: the turn shows only that file."""
    cli, _ = two
    change = ready(db, cfg, proj)
    folder = change.folder / "cli"
    commit_in(folder, "mine.txt", "before the run\n")
    commit_in(Path(cli), "theirs.txt", "from main\n")
    before = projects.heads(change, proj)
    git(folder, "-c", "user.email=a@b.c", "-c", "user.name=A", *how)
    commit_in(folder, "own.txt", "the run\n")
    projects.record_turn(db, change, proj, "r-one", before)
    change = projects.get_change(db, CID)
    turn = change.repos["cli"]["turns"]["r-one"]
    assert turn["onto"] == git(cli, "rev-parse", "main")
    assert [f["path"] for f in turn["files"]] == ["own.txt"]
    text, _ = projects.diff(change, "cli", "r-one")
    assert "+the run" in text and "theirs.txt" not in text and "mine.txt" not in text


def test_a_rebase_onto_main_does_not_show_in_the_turn(db, cfg, proj, two):
    moved_base_turn(db, cfg, proj, two, ["rebase", "main"])


def test_a_merge_of_main_does_not_show_in_the_turn(db, cfg, proj, two):
    moved_base_turn(db, cfg, proj, two, ["merge", "--no-edit", "main"])


def test_in_place_has_no_heads(db, cfg, proj):
    change = ready(db, cfg, proj, in_place=True)
    assert projects.heads(change, proj) == {}


def test_diff_is_cut(db, cfg, proj):
    change = ready(db, cfg, proj)
    commit_in(change.folder / "cli", "big.txt", "x" * 80 + "\n" * 1 + ("y" * 99 + "\n") * 5000)
    text, cut = projects.diff(change, "cli")
    assert cut is True and len(text.encode()) <= projects.DIFF_CAP


def test_merge_all_fast_forwards_every_changed_repo(db, cfg, proj, two):
    cli, api = two
    change = ready(db, cfg, proj)
    commit_in(change.folder / "cli", "a.txt", "a\n")
    commit_in(change.folder / "api", "b.txt", "b\n")
    tip = git(change.folder / "cli", "rev-parse", "HEAD")
    assert projects.merge_all(db, change, proj, anyway=False) == ["cli", "api"]
    assert git(cli, "rev-parse", "main") == tip and (Path(cli) / "a.txt").is_file()
    assert (Path(api) / "b.txt").is_file()
    assert f"nova/{CID}" not in branches(cli) and not change.folder.exists()
    assert projects.get_change(db, CID).state == "merged"


def test_merge_skips_unchanged_repos(db, cfg, proj, two):
    cli, api = two
    before = git(api, "rev-parse", "main")
    change = ready(db, cfg, proj)
    commit_in(change.folder / "cli", "a.txt", "a\n")
    assert projects.merge_all(db, change, proj, anyway=False) == ["cli"]
    assert git(api, "rev-parse", "main") == before and f"nova/{CID}" not in branches(api)
    assert projects.get_change(db, CID).state == "merged"


def test_merge_refuses_when_base_moved(db, cfg, proj, two):
    cli, api = two
    before = git(cli, "rev-parse", "main")
    change = ready(db, cfg, proj)
    commit_in(change.folder / "cli", "a.txt", "a\n")
    commit_in(change.folder / "api", "b.txt", "b\n")
    commit_in(Path(api), "other.txt", "o\n")  # main moved on in the owner's checkout
    with pytest.raises(ProjectError) as err:
        projects.merge_all(db, change, proj, anyway=False)
    assert err.value.status == 409
    assert str(err.value) == ('api: main has moved on since this run started. Reply to the run with '
                              '"Rebase onto main and fix conflicts", then merge again.')
    assert git(cli, "rev-parse", "main") == before and projects.get_change(db, CID).state == "open"


def test_merge_refuses_dirty_checkout(db, cfg, proj, two):
    cli, _ = two
    change = ready(db, cfg, proj)
    commit_in(change.folder / "cli", "a.txt", "a\n")
    (Path(cli) / "README.md").write_text("edited\n")
    with pytest.raises(ProjectError, match="cli: your checkout of main has uncommitted changes. "
                                           "Commit or stash them, then merge again."):
        projects.merge_all(db, change, proj, anyway=False)
    assert not (Path(cli) / "a.txt").exists()


def test_merge_when_base_not_checked_out(db, cfg, proj, two):
    cli, _ = two
    change = ready(db, cfg, proj)
    commit_in(change.folder / "cli", "a.txt", "a\n")
    tip = git(change.folder / "cli", "rev-parse", "HEAD")
    git(cli, "switch", "-q", "-c", "elsewhere")
    assert projects.merge_all(db, change, proj, anyway=False) == ["cli"]
    assert git(cli, "rev-parse", "main") == tip
    assert git(cli, "symbolic-ref", "--short", "HEAD") == "elsewhere" and not (Path(cli) / "a.txt").exists()


def test_merge_asks_when_tests_failed(db, cfg, proj, two):
    change = ready(db, cfg, proj)
    commit_in(change.folder / "api", "b.txt", "b\n")
    db.execute("UPDATE changes SET tests = ? WHERE id = ?",
               ('{"api": {"code": 1, "tail": "boom", "at": "x"}}', CID))
    db.commit()
    change = projects.get_change(db, CID)
    with pytest.raises(ProjectError, match="Tests failed in api. Merge anyway?") as err:
        projects.merge_all(db, change, proj, anyway=False)
    assert err.value.status == 412
    assert projects.merge_all(db, change, proj, anyway=True) == ["api"]


def test_merge_rolls_back_when_one_fails_late(db, cfg, proj, two):
    cli, api = two
    before = git(cli, "rev-parse", "main")
    change = ready(db, cfg, proj)
    commit_in(change.folder / "cli", "a.txt", "a\n")
    commit_in(change.folder / "api", "new.txt", "from the run\n")
    (Path(api) / "new.txt").write_text("the owner's own file\n")  # untracked: blocks the fast-forward
    with pytest.raises(ProjectError) as err:
        projects.merge_all(db, change, proj, anyway=False)
    assert err.value.status == 409 and "api" in str(err.value) and "put back" in str(err.value)
    assert git(cli, "rev-parse", "main") == before and not (Path(cli) / "a.txt").exists()
    assert (Path(api) / "new.txt").read_text() == "the owner's own file\n"
    assert projects.get_change(db, CID).state == "open"


def test_discard_removes_everything(db, cfg, proj, two):
    cli, api = two
    change = ready(db, cfg, proj)
    commit_in(change.folder / "cli", "a.txt", "a\n")
    projects.discard(db, change, proj)
    assert not change.folder.exists()
    for path in two:
        assert f"nova/{CID}" not in branches(path) and git(path, "status", "--porcelain") == ""
    assert projects.get_change(db, CID).state == "discarded"


def test_discard_in_place_never_touches_the_checkouts(db, cfg, proj, two):
    # an in-place change's folder holds links to the owner's repos: removing it must remove the links only
    change = ready(db, cfg, proj, in_place=True)
    projects.discard(db, change, proj)
    assert not change.folder.exists()
    for path in two:
        assert (Path(path) / "README.md").is_file() and git(path, "status", "--porcelain") == ""
