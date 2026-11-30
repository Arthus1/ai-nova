"""NOVA stands on its own: a fresh machine needs nothing from another tool, and the tracked tree holds no
personal paths, private addresses or work mail."""
import re
import subprocess
from dataclasses import fields
from pathlib import Path

from nova.config import Config

REPO = Path(__file__).resolve().parents[1]
TEXT = {".py", ".ts", ".tsx", ".css", ".md", ".toml", ".json", ".sh", ".html", ".mjs", ".cjs", ".service", ""}


def test_default_paths_are_novas_own(tmp_path):
    home = Path.home()
    own = (home / ".local" / "share" / "nova", home / ".config" / "nova", home / ".claude", home / ".claude.json",
           home / "projects", REPO)
    cfg = Config()
    for f in fields(cfg):
        value = getattr(cfg, f.name)
        for path in (value if isinstance(value, tuple) else (value,)):
            if isinstance(path, Path):
                assert any(path == base or base in path.parents for base in own), (f.name, path)
    assert cfg.env_file is None


def test_a_fresh_machine_starts_with_nothing_but_novas_folder(tmp_path):
    from dataclasses import replace

    from nova.api import create_app
    cfg = replace(Config(), data_dir=tmp_path / "data", ui_dist=tmp_path / "dist", vault_dir=None)
    create_app(cfg)
    made = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file())
    assert "data/secret" in made
    assert all(p.startswith("data/") for p in made), made


# The tree is published as it stands: no one's real home folder, LAN address or work email in a tracked text file.
HOME_PATH = re.compile(r"(?<![\w.-])/home/([A-Za-z0-9_.-]+)")
PRIVATE_IP = re.compile(r"(?<![\d.])(192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+)(?![\d.])")
MAC_HOME = re.compile(r"(?<![\w.-])/Users/([A-Za-z0-9_.-]+)")
WORK_MAIL = re.compile(r"@red" r"hat\.com", re.IGNORECASE)
FAKE_HOMES = {"user", "me", "tester", "tester-else"}
# Files that are about private ranges on purpose (none today): relative path -> allowed addresses.
PRIVATE_IP_OK: dict[str, set[str]] = {}
MORE_TEXT = {".jsonl", ".txt", ".yml", ".yaml"}
NOT_TEXT = {"LICENSE", "uv.lock", "ui/package-lock.json"}


def _tracked_text():
    names = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True).stdout
    for name in names.decode().split("\0"):
        path = REPO / name
        if name and name not in NOT_TEXT and path.is_file() and path.suffix in TEXT | MORE_TEXT:
            yield name, path.read_text(encoding="utf-8", errors="replace")


def test_no_personal_paths_addresses_or_mail_in_the_tracked_tree():
    hits = []
    for name, text in _tracked_text():
        for n, line in enumerate(text.splitlines(), 1):
            bad = [m.group(0) for m in HOME_PATH.finditer(line) if m.group(1) not in FAKE_HOMES]
            bad += [m.group(0) for m in MAC_HOME.finditer(line) if m.group(1) not in FAKE_HOMES]
            bad += [m for m in PRIVATE_IP.findall(line) if m not in PRIVATE_IP_OK.get(name, set())]
            bad += WORK_MAIL.findall(line)
            if bad:
                hits.append(f"{name}:{n}: {bad}")
    assert hits == []
