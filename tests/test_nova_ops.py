"""start-nova.sh and health-check-nova.sh do not print secrets and fail closed."""
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
START = REPO / "scripts" / "start-nova.sh"
HEALTH = REPO / "scripts" / "health-check-nova.sh"


def test_help_exits_cleanly():
    for script in (START, HEALTH):
        done = subprocess.run(["/bin/bash", str(script), "--help"], capture_output=True, text=True, timeout=15)
        assert done.returncode == 0, done.stderr
        assert "Usage" in done.stdout


def test_health_check_does_not_print_a_key_file(tmp_path):
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    key = tmp_path / "enmaas_key"
    key.write_text("super-secret-token\n")
    key.chmod(0o644)
    stub = "#!/bin/bash\nexit 1\n"
    for name in ("curl", "launchctl"):
        path = home / ".local" / "bin" / name
        path.write_text(stub)
        path.chmod(0o755)
    done = subprocess.run(
        ["/bin/bash", str(HEALTH)],
        env={
            "HOME": str(home),
            "PATH": "/usr/bin:/bin",
            "NOVA_ENMAAS_KEY_FILE": str(key),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 1
    combined = done.stdout + done.stderr
    assert "super-secret-token" not in combined
    assert "not mode 600" in combined
    assert "FAIL" in combined
