"""The optional modules, Home and Kitchen: `nova module [list | add NAME | remove NAME [--yes]]`.

Off is `[<name>] enabled = false` in nova.toml. Removing moves the module's own data files into
`<data_dir>/backups/module-<name>-<time>/` (never deletes them) and archives its skill; adding sets the key
back and puts the newest backup back when nothing is on disk. The vault, memory.db, runs.db and the
conversations are never touched.
"""

from __future__ import annotations

import importlib.util
import os
import pwd
import shlex
import shutil
import subprocess
import sys
import tomllib
from datetime import datetime
from pathlib import Path

from . import bundled, skills
from .config import DEFAULT_CONFIG_PATH, REPO_ROOT, Config

NAMES = ("home", "kitchen")
SKILL = {module: skill for skill, module in bundled.MODULE_OF.items()}
NEXT = {"home": "Connect Home Assistant on the Home page.",
        "kitchen": "Log in on the Kitchen page (or: uv run nova kitchen login)."}


def _files(cfg: Config, name: str) -> list[Path]:
    """The module's own data files, wherever they exist on disk."""
    found = [cfg.home_config_file, cfg.tuya_config_file] if name == "home" else [cfg.kitchen_dir]
    return [p for p in found if p.exists() or p.is_symlink()]


def _backups(cfg: Config, name: str) -> list[Path]:
    return sorted((cfg.data_dir / "backups").glob(f"module-{name}-*"))


def _config_path() -> Path:
    return Path(os.environ.get("NOVA_CONFIG") or DEFAULT_CONFIG_PATH)


def _enabled_line(name: str) -> object:
    path = _config_path()
    try:
        return tomllib.loads(path.read_text(encoding="utf-8")).get(name, {}).get("enabled")
    except (OSError, tomllib.TOMLDecodeError):
        return None


def _bad_value(name: str) -> str | None:
    """An error line when `[name] enabled` in nova.toml is not a true/false value (it would not be changed)."""
    value = _enabled_line(name)
    if value is None or isinstance(value, bool):
        return None
    return f"{_config_path()}: [{name}] enabled = {value!r} is not true or false. Fix that line by hand, then run this again."


def _set_enabled(name: str, value: bool) -> str | None:
    """`[name] enabled = value` in the user's nova.toml, through the installer's safe editor; an error line, or None."""
    spec = importlib.util.spec_from_file_location("install_config", REPO_ROOT / "scripts" / "install_config.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    path = _config_path()
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    helper.set_key(path, name, "enabled", ["true" if value else "false"], replace_if=not value, as_bool=True)
    if _enabled_line(name) is not value:
        return f"{path}: [{name}] enabled was not changed to {str(value).lower()}. Edit that line by hand."
    return None


def _service_config() -> Path | None:
    """The nova.toml the running `nova` user service reads: its NOVA_CONFIG, else the default under its own home."""
    shown = subprocess.run(["systemctl", "--user", "show", "nova", "-p", "Environment", "--value"],
                           capture_output=True, text=True)
    for word in shlex.split(shown.stdout) if shown.returncode == 0 else []:
        if word.startswith("NOVA_CONFIG="):
            return Path(word.split("=", 1)[1]).resolve()
    return (Path(pwd.getpwuid(os.getuid()).pw_dir) / ".config" / "nova" / "nova.toml").resolve()


def restart_services() -> str:
    """Restart the core and the runner only when the service is running and reads the nova.toml that was edited
    (systemctl --user reaches the real user bus whatever HOME is)."""
    active = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "nova"]).returncode == 0
    if not active or _service_config() != _config_path().resolve():
        return "Restart NOVA to apply."
    subprocess.run(["systemctl", "--user", "restart", "nova", "nova-runner"], check=False)
    return "Restarted nova and nova-runner."


def _transition(cfg: Config, name: str, status: str) -> str | None:
    """Archive (or bring back) the module's skill through the skills lifecycle; a line to print, or None."""
    folders = skills.Folders.from_config(cfg)
    skill = SKILL[name]
    folder = skills.find_skill(folders, skill, include_archived=status == "active")
    if folder is None or (status == "archived") != skills.is_under(folders.skills, folder):
        return None
    code, body = skills.transition(folders, str(folder / "SKILL.md"), status)
    return f"Skill {skill}: {status}." if code == 200 else f"Skill {skill} was not changed: {body.get('error')}"


def _list(cfg: Config) -> int:
    for name in NAMES:
        on = getattr(cfg, f"{name}_enabled")
        data = ", ".join(p.name for p in _files(cfg, name)) or "none"
        later = f"; backup: {_backups(cfg, name)[-1]}" if _backups(cfg, name) else ""
        print(f"{name:8} {'on ' if on else 'off'}  data on disk: {data}{later}")
    return 0


def _add(cfg: Config, name: str) -> int:
    if error := _bad_value(name) or _set_enabled(name, True):
        print(error)
        return 1
    print(f"{name}: enabled in {_config_path()}.")
    backups = [b for b in _backups(cfg, name) if any(b.iterdir())]
    if backups:
        newest = backups[-1]
        skipped = []
        for item in sorted(newest.iterdir()):
            dest = cfg.data_dir / item.name
            if dest.exists() or dest.is_symlink():
                skipped.append(item.name)
                continue
            try:
                shutil.move(item, dest)
                if dest.is_dir() and not dest.is_symlink():
                    dest.chmod(0o700)
            except OSError as exc:
                print(f"Stopped: could not restore {item.name} from {newest}: {exc}.")
                return 1
            print(f"Restored {dest}.")
        if skipped:
            print(f"Left in {newest} (already on disk, not overwritten): {', '.join(skipped)}.")
        if not any(newest.iterdir()):
            newest.rmdir()
    if line := _transition(cfg, name, "active"):
        print(line)
    elif skills.find_skill(skills.Folders.from_config(cfg), SKILL[name], include_archived=True) is None:
        for outcome in bundled.install(cfg, [SKILL[name]], modules_on=frozenset({name})):
            print(outcome.line())
    print(NEXT[name])
    print(restart_services())
    return 0


def _backup_folder(cfg: Config, name: str) -> Path:
    """A new private backup folder (a second one in the same second gets a number)."""
    root = cfg.data_dir / "backups"
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    stem = f"module-{name}-{datetime.now():%Y%m%d-%H%M%S}"
    for n in range(1000):
        folder = root / (stem if n == 0 else f"{stem}-{n}")
        try:
            folder.mkdir(mode=0o700)
        except FileExistsError:
            continue
        folder.chmod(0o700)
        return folder
    raise FileExistsError(stem)


def _remove(cfg: Config, name: str, yes: bool) -> int:
    if error := _bad_value(name):
        print(error)
        return 1
    files = _files(cfg, name)
    folders = skills.Folders.from_config(cfg)
    print(f"Removing the {name} module will:")
    print(f"  - set [{name}] enabled = false in {_config_path()}")
    for path in files:
        print(f"  - move {path} to a backup folder under {cfg.data_dir / 'backups'}")
    print("    (the module's settings and login files; nothing is deleted)")
    if skills.find_skill(folders, SKILL[name]):
        print(f"  - archive the {SKILL[name]} skill")
    print("  - restart nova and nova-runner if the nova service is running")
    print("Its history in NOVA's database (Kitchen shopping and plan, Home action log) stays, as do the vault, "
          "memory and conversations.")
    if not yes:
        if not sys.stdin.isatty():
            print("Not removed: no terminal to ask on. Run it again with --yes.")
            return 1
        if input("Go ahead? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing was changed.")
            return 1
    backup = None
    if files:
        backup = _backup_folder(cfg, name)
        moved = []
        try:
            for path in files:
                shutil.move(path, backup / path.name)
                moved.append(path.name)
        except OSError as exc:
            if not moved:
                backup.rmdir()
            print(f"Stopped: {exc}. Moved to {backup if moved else 'nowhere'}: {', '.join(moved) or 'nothing'}. "
                  f"[{name}] enabled is unchanged; move those back by hand or run `nova module add {name}`.")
            return 1
    if error := _set_enabled(name, False):
        print(error + (f" The data is in {backup}." if backup else ""))
        return 1
    if line := _transition(cfg, name, "archived"):
        print(line)
    print(f"{name}: off." + (f" Data kept in {backup}." if backup else ""))
    print(restart_services())
    return 0


def run(cfg: Config, action: str, name: str | None, yes: bool = False) -> int:
    if action == "list":
        return _list(cfg)
    if name not in NAMES:
        print(f"Choose a module: {', '.join(NAMES)}.")
        return 2
    return _add(cfg, name) if action == "add" else _remove(cfg, name, yes)
