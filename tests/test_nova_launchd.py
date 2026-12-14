"""scripts/nova-launchd-wrapper.sh and the LaunchAgent installer, with stub programs."""
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WRAPPER = REPO / "scripts" / "nova-launchd-wrapper.sh"
INSTALLER = REPO / "scripts" / "install-nova-launchagents.sh"


def stub(path: Path, body: str) -> None:
    path.write_text("#!/bin/bash\n" + body)
    path.chmod(0o755)


def run_wrapper(tmp_path: Path, *args: str, env_file: str | None = None, key_file: Path | None = None,
                extra_env: dict | None = None) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    log = tmp_path / "uv.log"
    stub(bin_dir / "uv", f'''
echo "ARGS:$*" >> {log}
if [ -n "${{OTHER_SECRET:-}}" ]; then echo "OTHER_SET" >> {log}; else echo "OTHER_UNSET" >> {log}; fi
if [ "${{ENMAAS_API_KEY:-}}" = "sekrit-value" ]; then echo "KEY_MATCH" >> {log}; else echo "KEY_MISS" >> {log}; fi
exit 0
''')
    stub(bin_dir / "opencode", "exit 0\n")
    stub(bin_dir / "agent", '''
if [ "$1" = "status" ]; then echo "Not logged in"; exit 0; fi
exit 0
''')
    key = key_file if key_file is not None else tmp_path / "missing-key"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(home),
        "NOVA_ENMAAS_KEY_FILE": str(key),
        "NOVA_ENV_FILE": env_file or str(home / ".cursor" / "missing.env"),
    }
    if extra_env:
        env.update(extra_env)
    done = subprocess.run(
        ["/bin/bash", str(WRAPPER), *args],
        env=env, capture_output=True, text=True, timeout=30,
    )
    done.log = log.read_text() if log.exists() else ""  # type: ignore[attr-defined]
    return done


def test_runner_exports_only_the_enmaas_key(tmp_path):
    env_file = tmp_path / "agentic-os.env"
    env_file.write_text('ENMAAS_API_KEY="sekrit-value"\nOTHER_SECRET=do-not-export\n')
    done = run_wrapper(tmp_path, "runner", env_file=str(env_file))
    assert done.returncode == 0, done.stderr
    assert "nova runner" in done.log
    assert "KEY_MATCH" in done.log
    assert "OTHER_UNSET" in done.log
    assert "sekrit-value" not in done.stdout + done.stderr
    assert "do-not-export" not in done.stdout + done.stderr


def test_runner_without_a_key_exits(tmp_path):
    done = run_wrapper(tmp_path, "runner")
    assert done.returncode == 1
    assert "ENMAAS_API_KEY" in done.stderr
    assert "sekrit-value" not in done.stdout + done.stderr


def test_runner_refuses_a_loose_key_file(tmp_path):
    key = tmp_path / "enmaas_key"
    key.write_text("super-secret-token\n")
    key.chmod(0o644)
    done = run_wrapper(tmp_path, "runner", key_file=key)
    assert done.returncode == 1
    assert "not mode 600" in done.stderr
    assert "super-secret-token" not in done.stdout + done.stderr
    assert not (tmp_path / "uv.log").exists()


def test_runner_warns_when_cursor_is_logged_out_and_still_starts(tmp_path):
    env_file = tmp_path / "agentic-os.env"
    env_file.write_text("ENMAAS_API_KEY=sekrit-value\n")
    done = run_wrapper(tmp_path, "runner", env_file=str(env_file))
    assert done.returncode == 0, done.stderr
    assert "Cursor runs need agent login or CURSOR_API_KEY" in done.stderr
    assert "KEY_MATCH" in done.log
    assert "sekrit-value" not in done.stdout + done.stderr


def test_installer_exits_2_when_uname_is_not_darwin(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub(bin_dir / "uname", 'echo Linux\n')
    done = subprocess.run(
        ["/bin/bash", str(INSTALLER)],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path / "home")},
        capture_output=True, text=True, timeout=30,
    )
    assert done.returncode == 2
    assert "macOS-only" in done.stderr
    assert not (tmp_path / "home" / "Library" / "LaunchAgents").exists()
