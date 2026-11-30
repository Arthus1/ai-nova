import json
import os
import sqlite3
import tempfile
from pathlib import Path

# Before anything from nova is imported: tests never see the owner's home. Defaults such as ~/.claude,
# ~/.claude.json or NOVA's data folder are read from Path.home() at import time, and a test that reached
# the real home once rewrote a live config file (2026-11-24).
REAL_HOME = os.environ.get("HOME", "")
os.environ["HOME"] = tempfile.mkdtemp(prefix="nova-tests-home-")
# Nor the owner's runtime folder: Hands-free sweeps its audio folder there when a core starts, and a live
# NOVA on the same port keeps its own under the real one.
os.environ["XDG_RUNTIME_DIR"] = tempfile.mkdtemp(prefix="nova-tests-run-")
# what the code expects to find in a home: an opencode binary (tests never run it; a run test brings its own)
_opencode = Path(os.environ["HOME"]) / ".local" / "bin" / "opencode"
_opencode.parent.mkdir(parents=True)
_opencode.write_text("#!/bin/sh\necho 'test stand-in for opencode' >&2\nexit 1\n")
_opencode.chmod(0o755)

import pytest  # noqa: E402

from nova.config import Config  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_herdr(monkeypatch):
    """A default Herdr() finds no herdr: tests never run the real one (it is on PATH); they pass `command=`."""
    from nova import terminals
    monkeypatch.setattr(terminals, "find", lambda: None)


@pytest.fixture(autouse=True)
def _no_real_opencode(monkeypatch):
    """A default Config looks for opencode on PATH: not in the owner's home (where the real one lives)."""
    from nova import config
    monkeypatch.setattr(config, "find_opencode", lambda: str(Path.home() / ".local" / "bin" / "opencode"))

# The columns of a memory table, in a throwaway file per test.
FACTS_SCHEMA = """
CREATE TABLE memory_conclusions (
  id TEXT PRIMARY KEY,
  session_id TEXT,
  content TEXT NOT NULL,
  tags TEXT NOT NULL DEFAULT '[]',
  embedding BLOB,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
  updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
"""


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def add_fact_row(db_path: Path, fact_id: str, content: str, tags: list[str],
                 updated_at: str = "2026-11-01T10:00:00Z") -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO memory_conclusions(id, content, tags, updated_at) VALUES (?,?,?,?)",
        (fact_id, content, json.dumps(tags), updated_at),
    )
    con.commit()
    con.close()


@pytest.fixture
def vault(tmp_path) -> Path:
    root = tmp_path / "vault"
    brain = root / "AI Brain"
    write(brain / "Repos" / "alpha.md",
          "---\ndoctype: ai-repo-profile\ntags:\n  - x\n---\n# Alpha\n\nAlpha is the web app repo. See [[beta]].\n")
    write(brain / "Decisions" / "beta.md",
          "---\ndoctype: ai-decision\n---\nWe decided to keep [[alpha|the repo]] and ignore [[missing]].\n")
    write(brain / "loose.md", "A loose note without frontmatter.\n")
    write(brain / ".obsidian" / "x.md", "obsidian internals\n")
    outside = tmp_path / "graphify-export"
    write(outside / "g.md", "graph export\n")
    (brain / "Graphify").symlink_to(outside, target_is_directory=True)
    write(root / "Private" / "secret.md", "never index me\n")
    return root


@pytest.fixture
def facts_db(tmp_path) -> Path:
    """NOVA's memory.db in the test's data folder (the `cfg` fixture's data_dir), with four facts."""
    from nova import memstore

    path = tmp_path / "data" / "memory.db"
    memstore.open_memory(path).close()
    add_fact_row(path, "f1", "The alpha repo builds with run-pod.sh and needs a rebuild after changes.", ["tool", "alpha"])
    add_fact_row(path, "f2", "Run consolidated: abc", ["consolidated"])
    add_fact_row(path, "f3", "Alex prefers uv over pip.", ["user_model"])
    add_fact_row(path, "f4", "Something odd happened on Tuesday.", ["weird"])
    return path


@pytest.fixture
def skills(tmp_path) -> Path:
    root = tmp_path / "skills"
    write(root / "graft" / "SKILL.md",
          "---\nname: graft\ndescription: Live code navigation with the graft CLI.\ndomain: dev-tools\n---\n# Graft\n\nSECRET BODY TEXT that must not be indexed.\n")
    write(root / "plain" / "SKILL.md",
          "---\nname: plain\ndescription: A skill with no domain.\n---\nbody\n")
    (root / "not-a-skill").mkdir()
    return root


@pytest.fixture
def cfg(tmp_path, vault, facts_db, skills) -> Config:
    claude_home = tmp_path / "claude-home"  # never the real ~/.claude in tests
    claude_home.mkdir()
    (claude_home / "skills").symlink_to(skills, target_is_directory=True)
    return Config(
        claude_home=claude_home,
        data_dir=tmp_path / "data",
        vault_dir=vault,
        skills_dir=skills,
        ui_dist=tmp_path / "dist",
        claude_projects=tmp_path / "claude-projects",
    )


CORPUS = {
    "voice-latency": "Voice needs the first spoken word within two to three seconds. Whisper hears, the model thinks, Piper speaks.",
    "ha-restart-bug": "The Home Assistant integration does not re-establish after a shutdown or restart of the pod.",
    "ollama-context-size": "Ollama ignores per request num_ctx on the v1 endpoint. The Modelfile value is the real context window.",
    "backup-drive": "Backups go to the external USB drive with rsync, incremental and non destructive.",
    "skill-write-gate": "Skills are installed through the manage API so the security scan runs first.",
    "kanban-child-runs": "Child runs are created with depends_on for sequential pipelines.",
    "tuya-cameras": "Tuya cameras need WebRTC because the HLS stream works once and then returns 404.",
    "jev-routing": "Jev picks a route for each utterance in about 0.3 seconds.",
    "fedora-upgrade": "The machine was upgraded to release 45 and the package manager moved the repository files.",
    "wifi-adapter": "The router's 5 GHz band was switched to channel 36 and the old wifi adapter was replaced with a USB stick.",
    "memory-budget": "Stored memory facts are limited by MEMORY_BUDGET_CHARS; a full budget returns 409.",
    "podman-cleanup": "Leftover buildah working containers should be removed to keep Podman clean.",
}


@pytest.fixture
def corpus_cfg(tmp_path) -> Config:
    root = tmp_path / "corpus"
    for stem, body in CORPUS.items():
        write(root / "Notes" / f"{stem}.md", body + "\n")
    return Config(
        data_dir=tmp_path / "corpus-data",
        vault_dir=root,
        vault_include=("Notes",),
        skills_dir=tmp_path / "absent-skills",
        claude_home=tmp_path / "absent-claude",
        ui_dist=tmp_path / "dist",
        claude_projects=tmp_path / "claude-projects",
    )

