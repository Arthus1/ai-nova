"""scripts/install.sh, run with stub programs on PATH and a throwaway HOME: never the real sudo, systemctl,
ollama, dnf or uv."""
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from nova.config import load_config

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "install.sh"
SYSTEM_TOOLS = ("bash", "env", "mkdir", "cp", "cat", "grep", "sed", "awk", "seq", "sleep", "dirname", "basename",
                "printf", "tr", "head", "tail", "rm", "ls", "chmod", "sort", "uname", "id", "mktemp", "cut", "wc", "cksum")


def stub(path: Path, body: str) -> None:
    path.write_text("#!/bin/bash\n" + body)
    path.chmod(0o755)


@pytest.fixture
def box(tmp_path):
    """A PATH holding only the basic tools and stubs; `log` records every stub call."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in SYSTEM_TOOLS:
        real = shutil.which(tool)
        if real:
            (bin_dir / tool).symlink_to(real)
    log = tmp_path / "calls.log"
    log.write_text("")
    logline = f'echo "$(basename "$0") $*" >> {log}\n'
    stub(bin_dir / "uv", logline + f'''if [ "$1" = run ] && [ "$2" = python ]; then shift 2; exec {sys.executable} -I "$@"; fi
if [ "$1" = run ] && [ "$2" = nova ] && [ "$3" = preflight ]; then
  echo "– Lidl session: off"; echo "3 pass · 1 warn · 0 fail · 1 off"; fi
exit 0
''')
    for name in ("git", "node", "npm", "curl", "systemctl", "loginctl", "sudo", "dnf"):
        body = logline
        if name == "systemctl":
            body += '[ "$1" = list-unit-files ] && echo "ollama.service enabled"\n'
            body += '[ "$2" = is-active ] && [ -z "$NOVA_TEST_ACTIVE" ] && exit 3\n'
        if name == "sudo":
            body += 'exit 0\n'
        stub(bin_dir / name, body + "exit 0\n")
    stub(bin_dir / "ollama", logline + f'''if [ "$1" = pull ] && [[ " $NOVA_TEST_PULL_FAIL " == *" $2 "* ]]; then echo "Error: pull model manifest: 412: requires a newer version of Ollama"; exit 1; fi
if [ "$1" = pull ]; then printf 'pulling manifest \\033[?25l\\rpulling 100%%\\nsuccess\\n'; fi
exit 0
''')
    home = tmp_path / "home"
    home.mkdir()
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       32000000 kB\n")
    env = {"PATH": str(bin_dir), "HOME": str(home), "USER": "tester", "NOVA_INSTALL_MEMINFO": str(meminfo)}

    class Box:
        pass

    b = Box()
    b.bin, b.log, b.home, b.env, b.meminfo = bin_dir, log, home, env, meminfo
    b.conf = home / ".config" / "nova" / "nova.toml"
    b.run = lambda *args, **extra: subprocess.run([str(bin_dir / "bash"), str(SCRIPT), "--yes", *args], cwd=REPO,
                                                  env={**env, **extra}, capture_output=True, text=True, timeout=120,
                                                  stdin=subprocess.DEVNULL)
    b.run_asking = lambda *args, **extra: subprocess.run(  # no --yes, no terminal: nobody can answer
        [str(bin_dir / "bash"), str(SCRIPT), *args], cwd=REPO, env={**env, **extra}, capture_output=True,
        text=True, timeout=120, stdin=subprocess.DEVNULL)
    b.calls = lambda: log.read_text().splitlines()
    b.mem = lambda gb: meminfo.write_text(f"MemTotal: {gb * 1024 * 1024} kB\n")
    b.toml = lambda: tomllib.loads(b.conf.read_text())
    return b


QUIET = ("--notes", "none", "--ollama", "no", "--services", "no", "--linger", "no")


def test_a_missing_prerequisite_stops_with_the_install_line(box):
    (box.bin / "git").unlink()
    done = box.run(*QUIET)
    assert done.returncode == 1
    assert "Missing: git" in done.stdout and "sudo dnf install git uv nodejs-npm curl" in done.stdout
    assert not any(c.startswith("uv") for c in box.calls())  # nothing was built


def test_without_dnf_the_line_is_generic(box):
    (box.bin / "git").unlink()
    (box.bin / "dnf").unlink()
    done = box.run(*QUIET)
    assert done.returncode == 1 and "package manager" in done.stdout and "dnf" not in done.stdout


@pytest.mark.parametrize(("manager", "line"), [
    ("apt-get", "sudo apt install git curl npm"), ("pacman", "sudo pacman -S git uv nodejs npm curl")])
def test_debian_ubuntu_and_arch_get_their_own_install_line(box, manager, line):
    (box.bin / "git").unlink()
    (box.bin / "dnf").unlink()
    stub(box.bin / manager, "exit 0\n")
    done = box.run(*QUIET)
    assert done.returncode == 1 and line in done.stdout and "dnf" not in done.stdout
    assert ("docs.astral.sh/uv" in done.stdout) == (manager == "apt-get")  # uv is not an apt package


def test_nothing_optional_touches_a_service(box):
    done = box.run(*QUIET)
    assert done.returncode == 0, done.stdout + done.stderr
    calls = box.calls()
    assert not any(c.startswith(("systemctl", "loginctl", "sudo", "ollama", "dnf")) and "is-active" not in c for c in calls)
    assert "uv sync" in calls and "npm --prefix ui run build" in calls
    config = load_config(box.conf)  # the written file loads
    assert config.vault_dir is None


def test_a_starter_vault_is_made_and_written_to_the_config(box):
    vault = box.home / "Documents" / "NOVA"
    done = box.run("--notes", f"starter:{vault}", "--ollama", "no", "--services", "no")
    assert done.returncode == 0, done.stdout + done.stderr
    for name in ("Repos", "Tools", "Errors", "Decisions", "Learnings", "Queries"):
        assert (vault / "AI Brain" / name).is_dir()
    assert (vault / "AI Brain" / "hot.md").is_file() and (vault / "AI Brain" / "_index.md").is_file()
    assert box.toml()["vault"] == {"dir": str(vault), "include": ["AI Brain"]}
    config = load_config(box.conf)
    assert config.vault_dir == vault and config.vault_include == ("AI Brain",)


def test_an_existing_vault_lists_its_folders_or_takes_ai_brain(box, tmp_path):
    vault = tmp_path / "vault"
    for d in ("Daily", "Projects", ".obsidian"):
        (vault / d).mkdir(parents=True)
    done = box.run("--notes", f"existing:{vault}", "--ollama", "no", "--services", "no")
    assert done.returncode == 0, done.stdout + done.stderr
    assert box.toml()["vault"]["include"] == ["Daily", "Projects"]
    (vault / "AI Brain").mkdir()
    box.conf.unlink()
    box.run("--notes", f"existing:{vault}", "--ollama", "no", "--services", "no")
    assert box.toml()["vault"]["include"] == ["AI Brain"]
    assert box.run("--notes", f"existing:{tmp_path / 'nope'}", "--ollama", "no").returncode == 1


@pytest.mark.parametrize("gb, model", [(6, "qwen3.5:2b"), (12, "qwen3.5:4b"), (32, "qwen3.5:9b")])
def test_the_model_follows_the_memory(box, gb, model):
    box.mem(gb)
    done = box.run("--notes", "none", "--ollama", "yes", "--services", "no")
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"ollama pull {model}" in box.calls()
    assert "sudo systemctl enable --now ollama" in box.calls()
    assert box.toml()["brain"]["boot"] == f"ollama:{model}"
    assert load_config(box.conf).boot_brain == f"ollama:{model}"


def test_a_failing_pull_falls_back_to_a_smaller_model_then_gives_up(box):
    box.mem(32)
    done = box.run("--notes", "none", "--ollama", "yes", "--services", "no", NOVA_TEST_PULL_FAIL="qwen3.5:9b")
    assert box.toml()["brain"]["boot"] == "ollama:qwen3.5:4b" and "Could not pull qwen3.5:9b" in done.stdout
    box.conf.unlink()
    done = box.run("--notes", "none", "--ollama", "yes", "--services", "no",
                   NOVA_TEST_PULL_FAIL="qwen3.5:9b qwen3.5:4b qwen3.5:2b qwen3:8b qwen3:4b qwen3:1.7b qwen3:0.6b")
    assert done.returncode == 0 and "No model could be pulled" in done.stdout
    assert "boot" not in box.toml()["brain"]


def test_ollama_is_installed_from_dnf_when_missing(box):
    (box.bin / "ollama").unlink()
    stub(box.bin / "dnf", f'echo "dnf $*" >> {box.log}\n'
         f'[ "$1" = install ] && printf \'#!/bin/bash\\nexit 0\\n\' > {box.bin}/ollama && chmod +x {box.bin}/ollama\nexit 0\n')
    done = box.run("--notes", "none", "--ollama", "yes", "--services", "no")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "sudo dnf install -y ollama" in box.calls()


def test_ollama_is_installed_from_pacman_when_missing(box):
    (box.bin / "ollama").unlink()
    (box.bin / "dnf").unlink()
    stub(box.bin / "pacman", f'echo "pacman $*" >> {box.log}\nexit 0\n')
    stub(box.bin / "sudo", f'echo "sudo $*" >> {box.log}\n[ "$2" = pacman ] && printf \'#!/bin/bash\\nexit 0\\n\' > {box.bin}/ollama && chmod +x {box.bin}/ollama\nexit 0\n')
    done = box.run("--notes", "none", "--ollama", "yes", "--services", "no")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "sudo pacman -S --noconfirm ollama" in box.calls() and "curl -fsSL" not in done.stdout


def test_a_rerun_keeps_what_the_user_edited(box):
    box.mem(12)
    args = ("--notes", f"starter:{box.home / 'n'}", "--ollama", "yes", "--services", "no")
    box.run(*args)
    text = box.conf.read_text().replace('boot = "ollama:qwen3.5:4b"', 'boot = "claude:haiku"')
    box.conf.write_text(text.replace(f'dir = "{box.home / "n"}"', 'dir = "/my/own/notes"'))
    done = box.run(*args)
    assert done.returncode == 0
    assert box.toml()["brain"]["boot"] == "claude:haiku" and box.toml()["vault"]["dir"] == "/my/own/notes"
    assert box.conf.read_text().count("[vault]") == 1 and box.conf.read_text().count("[brain]") == 1


def test_services_and_linger_when_wanted(box):
    done = box.run("--notes", "none", "--ollama", "no", "--services", "yes", "--linger", "yes")
    assert done.returncode == 0, done.stdout + done.stderr
    calls = box.calls()
    assert "systemctl --user daemon-reload" in calls
    assert "systemctl --user enable --now nova nova-runner" in calls
    assert "sudo loginctl enable-linger tester" in calls
    assert (box.home / ".config" / "systemd" / "user" / "nova.service").is_file()
    assert "1 off" in done.stdout and "Lidl session" in done.stdout  # the closing block lists what is off


def test_nova_that_does_not_start_is_exit_1(box):
    stub(box.bin / "curl", "exit 22\n")
    (box.bin / "sleep").unlink()
    stub(box.bin / "sleep", "exit 0\n")
    done = box.run("--notes", "none", "--ollama", "no", "--services", "yes", "--linger", "no")
    assert done.returncode == 1 and "did not answer" in done.stdout


def test_the_port_comes_from_nova_toml(box):
    box.conf.parent.mkdir(parents=True)
    box.conf.write_text("[server]\nport = 4999\n")
    done = box.run("--notes", "none", "--ollama", "no", "--services", "yes", "--linger", "no")
    assert "http://127.0.0.1:4999" in done.stdout


def test_the_internet_installer_is_never_run_by_a_flag(box):
    (box.bin / "ollama").unlink()
    (box.bin / "dnf").unlink()
    for args in (("--yes",), ("--yes", "--ollama", "yes"), ("--ollama", "yes")):
        done = box.run_asking(*args, "--notes", "none", "--services", "no")
        assert "curl -fsSL https://ollama.com/install.sh | sh" in done.stdout and "Not run" in done.stdout
        assert not any("ollama.com/install.sh" in c for c in box.calls())


def test_without_a_terminal_or_yes_sudo_questions_default_to_no(box):
    done = box.run_asking("--notes", "none", "--services", "yes")
    assert done.returncode == 0, done.stdout + done.stderr
    calls = box.calls()
    assert not any(c.startswith(("sudo", "dnf", "ollama", "loginctl")) for c in calls)
    assert "systemctl --user enable --now nova nova-runner" in calls  # a user service needs no sudo: its default is yes
    assert "sudo loginctl enable-linger" in done.stdout  # printed for later
    assert "ollama pull" in done.stdout


def test_an_explicit_flag_may_answer_a_sudo_question_without_a_terminal(box):
    done = box.run_asking("--notes", "none", "--ollama", "yes", "--services", "yes", "--linger", "yes")
    assert "sudo systemctl enable --now ollama" in box.calls() and "sudo loginctl enable-linger tester" in box.calls()
    assert done.returncode == 0


@pytest.mark.parametrize("folder", ['my notes', 'say "hi"', "back\\slash", "uni\u00e9"])
def test_awkward_paths_are_written_as_valid_toml(box, tmp_path, folder):
    vault = tmp_path / folder
    (vault / "Sub dir").mkdir(parents=True)
    done = box.run("--notes", f"existing:{vault}", "--ollama", "no", "--services", "no")
    assert done.returncode == 0, done.stdout + done.stderr
    assert box.toml()["vault"] == {"dir": str(vault), "include": ["Sub dir"]}


def test_a_path_with_a_newline_is_refused_and_the_file_is_left_alone(box, tmp_path):
    vault = tmp_path / "bad\nname"
    vault.mkdir()
    box.conf.parent.mkdir(parents=True)
    box.conf.write_text("[vault]\n# dir = \"x\"\n")
    done = box.run("--notes", f"existing:{vault}", "--ollama", "no", "--services", "no")
    assert done.returncode != 0 and "control character" in done.stderr
    assert box.conf.read_text() == "[vault]\n# dir = \"x\"\n"


def test_existing_vault_skips_symlinks_and_dot_folders(box, tmp_path):
    vault = tmp_path / "vault"
    for d in ("Real", ".hidden"):
        (vault / d).mkdir(parents=True)
    (vault / "Link").symlink_to(tmp_path)
    done = box.run("--notes", f"existing:{vault}", "--ollama", "no", "--services", "no")
    assert done.returncode == 0 and box.toml()["vault"]["include"] == ["Real"]


def test_the_helper_prefers_the_live_key_and_keeps_the_file_mode(tmp_path):
    sys.path.insert(0, str(REPO / "scripts"))
    import install_config

    conf = tmp_path / "nova.toml"
    conf.write_text('[brain]\n# boot = "example"\nboot = "ollama:qwen3.5:9b"\n')
    conf.chmod(0o600)
    assert install_config.set_key(conf, "brain", "boot", ["ollama:qwen3.5:2b"], replace_if="ollama:qwen3.5:9b")
    assert conf.read_text() == '[brain]\n# boot = "example"\nboot = "ollama:qwen3.5:2b"\n'
    assert (conf.stat().st_mode & 0o777) == 0o600
    assert not install_config.set_key(conf, "brain", "boot", ["other"])  # the user's value stays
    assert not list(tmp_path.glob(".nova.toml.*"))  # no temp file left behind


def test_older_ollama_falls_back_to_qwen3_and_says_why(box):
    box.mem(32)
    old = "qwen3.5:9b qwen3.5:4b qwen3.5:2b"
    done = box.run("--notes", "none", "--ollama", "yes", "--services", "no", NOVA_TEST_PULL_FAIL=old)
    assert box.toml()["brain"]["boot"] == "ollama:qwen3:8b"
    assert done.stdout.count("needs a newer version") == 1 and "ollama.com" in done.stdout
    box.conf.unlink()
    box.mem(6)
    box.run("--notes", "none", "--ollama", "yes", "--services", "no", NOVA_TEST_PULL_FAIL="qwen3.5:2b")
    assert box.toml()["brain"]["boot"] == "ollama:qwen3:1.7b"


def test_the_later_hint_names_the_model_for_this_memory(box):
    box.mem(12)
    done = box.run("--notes", "none", "--ollama", "no", "--services", "no")
    assert "ollama pull qwen3.5:4b" in done.stdout
    box.mem(32)
    assert "ollama pull qwen3.5:9b" in box.run("--notes", "none", "--ollama", "no", "--services", "no").stdout


def test_a_quiet_pull_shows_no_escape_codes(box):
    done = box.run("--notes", "none", "--ollama", "yes", "--services", "no")
    assert "\x1b" not in done.stdout and "success" in done.stdout


def test_running_services_are_restarted_when_the_config_changed(box):
    args = ("--notes", f"starter:{box.home / 'n'}", "--ollama", "no", "--services", "yes", "--linger", "no")
    box.run(*args)  # first run: nothing was running, nothing to restart
    assert "systemctl --user restart nova nova-runner" not in box.calls()
    box.run(*args, NOVA_TEST_ACTIVE="1")  # rerun, nothing changed
    assert "systemctl --user restart nova nova-runner" not in box.calls()
    box.mem(12)
    box.run("--notes", f"starter:{box.home / 'n'}", "--ollama", "yes", "--services", "yes", "--linger", "no",
            NOVA_TEST_ACTIVE="1")
    assert "systemctl --user restart nova nova-runner" in box.calls()


def test_the_starter_vault_has_a_real_note(box):
    vault = box.home / "v"
    box.run("--notes", f"starter:{vault}", "--ollama", "no", "--services", "no")
    note = (vault / "AI Brain" / "Learnings" / "Welcome to NOVA.md").read_text()
    assert note.startswith("---\n") and "NOVA is a local assistant" in note and str(box.conf) in note


# -- agents ---------------------------------------------------------------------------

def npm_makes_binaries(box):
    """An npm stub that, like the real one, puts the program in <prefix>/bin."""
    stub(box.bin / "npm", f'''echo "npm $*" >> {box.log}
if [ "$1" = install ]; then
  while [ $# -gt 0 ]; do case "$1" in --prefix) prefix="$2"; shift ;; *) pkg="$1" ;; esac; shift; done
  mkdir -p "$prefix/bin"
  case "$pkg" in @opencode/cli) n=opencode ;; @anthropic-ai/claude-code) n=claude ;; @openai/codex) n=codex ;; esac
  printf '#!/bin/sh\\n' > "$prefix/bin/$n"; chmod +x "$prefix/bin/$n"
fi
exit 0
''')


def installs(box):
    return [c for c in box.calls() if c.startswith("npm install")]


def test_agents_flag_installs_the_npm_ones_into_local_without_sudo(box):
    npm_makes_binaries(box)
    done = box.run(*QUIET, "--agents", "opencode,claude,codex")
    assert done.returncode == 0, done.stdout + done.stderr
    prefix = f"--prefix {box.home}/.local"
    assert installs(box) == [f"npm install -g {prefix} @opencode/cli", f"npm install -g {prefix} @anthropic-ai/claude-code",
                             f"npm install -g {prefix} @openai/codex"]
    assert not any(c.startswith(("sudo", "curl")) for c in box.calls())
    for line in ("opencode auth login", "run claude once to log in", "codex login"):
        assert line in done.stdout


def npm_12(box):
    """npm_makes_binaries, reporting version 12 (it runs no install script unless the package is named)."""
    npm_makes_binaries(box)
    text = (box.bin / "npm").read_text()
    (box.bin / "npm").write_text(text.replace("\nif [", '\n[ "$1" = --version ] && echo 12.2.3\nif [', 1))


def test_npm_12_is_told_to_run_the_install_script_of_the_package_only(box):
    npm_12(box)
    done = box.run(*QUIET, "--agents", "opencode,claude,codex")
    assert done.returncode == 0, done.stdout + done.stderr
    prefix = f"--prefix {box.home}/.local"
    assert installs(box) == [f"npm install -g {prefix} --allow-scripts={p} {p}"
                             for p in ("@opencode/cli", "@anthropic-ai/claude-code", "@openai/codex")]
    assert box.toml()["runs"]["opencode_bin"] == f"{box.home}/.local/bin/opencode"


def test_npm_12_upgrade_and_its_hints_name_the_package_too(box):
    npm_12(box)
    local = box.home / ".local" / "bin"
    done = box.run(*QUIET, "--agents", "opencode", PATH=old_opencode(box, local))
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"npm install -g --prefix {box.home}/.local --allow-scripts=@opencode/cli @opencode/cli" in box.calls()
    stub(box.bin / "npm", '[ "$1" = --version ] && echo 12.0.0\n[ "$1" = install ] && exit 1\nexit 0\n')
    done = box.run(*QUIET, "--agents", "codex")
    assert 'Try it yourself: npm install -g --prefix "$HOME/.local" --allow-scripts=@openai/codex @openai/codex' in done.stdout


def test_the_services_are_told_where_the_programs_are(box):
    npm_makes_binaries(box)
    done = box.run(*QUIET, "--agents", "opencode,claude,codex")
    assert done.returncode == 0, done.stdout + done.stderr
    local = f"{box.home}/.local/bin"
    config = box.toml()
    assert config["runs"]["opencode_bin"] == f"{local}/opencode"
    assert config["claude"]["bin"] == f"{local}/claude" and config["codex"]["bin"] == f"{local}/codex"
    assert f"{local} is not on your PATH" in done.stdout  # the test PATH lacks it
    assert load_config(box.conf).codex_explicit


def test_a_path_that_has_local_bin_gets_no_warning(box):
    npm_makes_binaries(box)
    done = box.run(*QUIET, "--agents", "codex", PATH=f"{box.env['PATH']}:{box.home}/.local/bin")
    assert done.returncode == 0 and "is not on your PATH" not in done.stdout


def old_opencode(box, where, version="1.19.6"):
    """An opencode 1 at `where` (a folder that is put on PATH); in ~/.local it is npm's opencode-ai."""
    where.mkdir(parents=True, exist_ok=True)
    stub(where / "opencode", f'[ "$1" = --version ] && echo "{version}"\nexit 0\n')
    if where == box.home / ".local" / "bin":
        (box.home / ".local" / "lib" / "node_modules" / "opencode-ai").mkdir(parents=True)
    return f"{where}:{box.env['PATH']}"


def agent_npm(box):
    return [c for c in box.calls() if c.startswith(("npm install -g", "npm uninstall -g"))]


def test_opencode_1_in_local_is_replaced_by_opencode_2_when_asked(box):
    npm_makes_binaries(box)
    local = box.home / ".local" / "bin"
    path = old_opencode(box, local)
    done = box.run(*QUIET, "--agents", "opencode", PATH=path)
    assert done.returncode == 0, done.stdout + done.stderr
    prefix = f"--prefix {box.home}/.local"
    assert agent_npm(box) == [f"npm uninstall -g {prefix} opencode-ai", f"npm install -g {prefix} @opencode/cli"]
    assert "opencode 1.19.6 is installed, but NOVA needs opencode 2" in done.stdout
    assert box.toml()["runs"]["opencode_bin"] == f"{local}/opencode"
    assert "still there" not in done.stdout and "opencode auth login" in done.stdout


def test_opencode_1_elsewhere_stays_and_nova_is_pointed_at_opencode_2(box):
    npm_makes_binaries(box)
    path = old_opencode(box, box.home / "elsewhere", version="opencode v1.4.0")
    done = box.run(*QUIET, "--agents", "opencode", PATH=path)
    assert done.returncode == 0, done.stdout + done.stderr
    prefix = f"--prefix {box.home}/.local"
    assert agent_npm(box) == [f"npm install -g {prefix} @opencode/cli"]
    assert box.toml()["runs"]["opencode_bin"] == f"{box.home}/.local/bin/opencode"
    assert f"The old opencode at {box.home}/elsewhere/opencode is still there" in done.stdout


def test_opencode_1_is_not_replaced_without_a_yes(box):
    path = old_opencode(box, box.home / ".local" / "bin")
    done = box.run(*QUIET, PATH=path)  # --yes alone never installs or replaces an agent
    assert done.returncode == 0, done.stdout + done.stderr
    assert not agent_npm(box)
    assert "Not upgraded" in done.stdout and "npm install -g --prefix" in done.stdout


def test_opencode_2_is_left_alone(box):
    npm_makes_binaries(box)
    path = old_opencode(box, box.home / "elsewhere", version="opencode v2.4.3")
    done = box.run(*QUIET, "--agents", "opencode", PATH=path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert not agent_npm(box) and "needs opencode 2" not in done.stdout


def test_a_failed_upgrade_says_so_once_and_keeps_going(box):
    # the uninstall works (opencode 1 is gone), the install fails: no second attempt by the plain install step
    local = box.home / ".local" / "bin"
    stub(box.bin / "npm", f'echo "npm $*" >> {box.log}\n[ "$1" = uninstall ] && rm -f {local}/opencode\n'
                          '[ "$1" = install ] && exit 1\nexit 0\n')
    path = old_opencode(box, local)
    done = box.run(*QUIET, "--agents", "opencode", PATH=path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert [c for c in agent_npm(box) if c.startswith("npm install")] == [
        f"npm install -g --prefix {box.home}/.local @opencode/cli"]
    assert done.stdout.count("did not work") == 1 and "Installing opencode 2 did not work" in done.stdout
    assert "Removing opencode 1 from" in done.stdout


def test_cursor_by_flag_only_prints_its_command(box):
    done = box.run(*QUIET, "--agents", "cursor")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "curl https://cursor.com/install -fsS | bash" in done.stdout and "Not run" in done.stdout
    assert not any(c.startswith("curl") for c in box.calls()) and not installs(box)


def test_yes_alone_installs_no_agent(box):
    done = box.run(*QUIET)
    assert done.returncode == 0 and not installs(box)
    assert not any(c.startswith("curl") for c in box.calls())
    assert "curl https://cursor.com/install -fsS | bash" in done.stdout  # printed, never run


def test_agents_none_installs_nothing(box):
    done = box.run(*QUIET, "--agents", "none")
    assert done.returncode == 0 and not installs(box) and "cursor.com" not in done.stdout


def test_an_unknown_agent_is_refused_before_anything_runs(box):
    done = box.run(*QUIET, "--agents", "opencode,gemini")
    assert done.returncode == 2 and "unknown agent: gemini" in done.stderr
    assert box.calls() == []


def test_an_agent_that_is_already_there_is_not_installed_again(box):
    stub(box.bin / "codex", "exit 0\n")
    done = box.run(*QUIET, "--agents", "codex")
    assert done.returncode == 0 and not installs(box) and "found    codex" in done.stdout


def test_an_install_that_leaves_no_program_says_so(box):
    done = box.run(*QUIET, "--agents", "codex")  # the plain npm stub succeeds but makes no binary
    assert done.returncode == 0 and "npm finished but codex is not in ~/.local/bin" in done.stdout
    assert "codex" not in box.toml()


def test_a_failed_npm_install_says_it_did_not_work(box):
    stub(box.bin / "npm", '[ "$1" = install ] && exit 1\nexit 0\n')
    done = box.run(*QUIET, "--agents", "codex")
    assert done.returncode == 0 and "Installing Codex did not work" in done.stdout


def test_a_failing_config_write_does_not_stop_the_login_lines(box):
    npm_makes_binaries(box)
    uv = (box.bin / "uv").read_text()
    # the helper (uv run python .../install_config.py set ...) fails only for the agents' keys
    stub(box.bin / "uv", uv.replace('if [ "$1" = run ] && [ "$2" = python ]; then',
                                    'if [ "$1" = run ] && [ "$2" = python ] && [ "$4" = set ] && [ "$6" = codex ]; then exit 1; fi\n'
                                    'if [ "$1" = run ] && [ "$2" = python ]; then', 1))
    done = box.run(*QUIET, "--agents", "codex,opencode")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Could not write bin to" in done.stdout and '[codex] bin = ' in done.stdout
    assert "codex login" in done.stdout and "opencode auth login" in done.stdout
    assert "opencode_bin" in box.toml()["runs"]


def test_the_modules_default_to_no_and_a_flag_answers(box):
    box.run(*QUIET)
    assert box.toml()["home"]["enabled"] is False and box.toml()["kitchen"]["enabled"] is False
    box.conf.unlink()
    box.run(*QUIET, "--home", "yes", "--kitchen", "no")
    assert box.toml()["home"]["enabled"] is True and box.toml()["kitchen"]["enabled"] is False


def test_a_rerun_never_flips_a_module_the_user_set(box):
    box.run(*QUIET, "--home", "no")
    box.conf.write_text(re.sub(r"(?m)^enabled = false", "enabled = true", box.conf.read_text(), count=1))  # [home] first
    box.run(*QUIET, "--home", "no", "--kitchen", "yes")  # both keys are set now: neither flips
    assert box.toml()["home"]["enabled"] is True and box.toml()["kitchen"]["enabled"] is False


def test_an_existing_config_without_the_keys_keeps_both_modules_on(box):
    box.conf.parent.mkdir(parents=True)
    box.conf.write_text("[brain]\nboot = \"claude:haiku\"\n")
    box.run(*QUIET)
    assert "home" not in box.toml() and "kitchen" not in box.toml()


def test_the_helper_writes_a_bool_and_only_flips_with_replace_if(tmp_path):
    sys.path.insert(0, str(REPO / "scripts"))
    import install_config

    conf = tmp_path / "nova.toml"
    conf.write_text("[kitchen]\n# enabled = true\nlanguage = \"pl-PL\"\n")
    assert install_config.set_key(conf, "kitchen", "enabled", ["false"], as_bool=True)
    assert conf.read_text() == '[kitchen]\nenabled = false\nlanguage = "pl-PL"\n'
    assert not install_config.set_key(conf, "kitchen", "enabled", ["true"], as_bool=True)  # the set value stays
    assert install_config.set_key(conf, "kitchen", "enabled", ["true"], as_bool=True, replace_if=False)
    assert tomllib.loads(conf.read_text())["kitchen"] == {"enabled": True, "language": "pl-PL"}


def test_an_existing_config_gets_only_the_module_with_its_own_flag(box):
    box.conf.parent.mkdir(parents=True)
    box.conf.write_text("[brain]\nboot = \"claude:haiku\"\n")
    box.run(*QUIET, "--home", "yes")
    assert box.toml()["home"] == {"enabled": True} and "kitchen" not in box.toml()


# -- awk, Voice tools and WSL -----------------------------------------------------------

def wsl_box(box, tmp_path, pid1="systemd"):
    """Make the box look like WSL: the interop file exists and PID 1 is `pid1`."""
    interop, comm = tmp_path / "WSLInterop", tmp_path / "pid1comm"
    interop.write_text("")
    comm.write_text(pid1 + "\n")
    box.env.update(NOVA_INSTALL_WSLINTEROP=str(interop), NOVA_INSTALL_PID1=str(comm))
    stub(box.bin / "powershell.exe", f'echo "$(basename "$0") $*" >> {box.log}\nexit 0\n')


def powershell_calls(box):
    return [c for c in box.calls() if c.startswith("powershell.exe")]


def test_a_missing_awk_stops_and_names_gawk(box):
    (box.bin / "awk").unlink()
    done = box.run(*QUIET)
    assert done.returncode == 1 and "Missing: awk" in done.stdout and "gawk" in done.stdout


def test_missing_voice_tools_do_not_stop_the_install(box):
    done = box.run(*QUIET)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Voice (optional)" in done.stdout and "missing here: ffmpeg pw-record pw-play" in done.stdout
    assert "sudo dnf install ffmpeg-free pipewire-utils" in done.stdout


def test_not_on_wsl_nothing_about_windows_runs(box):
    stub(box.bin / "powershell.exe", f'echo "$(basename "$0") $*" >> {box.log}\nexit 0\n')
    done = box.run(*QUIET, "--wsl-keepalive", "yes", "--wsl-voice", "yes")
    assert done.returncode == 0 and "Windows (WSL)" not in done.stdout
    assert not powershell_calls(box) and not any(c.startswith(("sudo", "dnf")) for c in box.calls())


def test_wsl_without_systemd_stops_with_the_way_to_switch_it_on(box, tmp_path):
    wsl_box(box, tmp_path, pid1="init")
    done = box.run(*QUIET)
    assert done.returncode == 1 and "systemd=true" in done.stdout and "wsl --shutdown" in done.stdout
    assert not any(c.startswith("uv") for c in box.calls())


def test_the_keepalive_shortcut_is_made_for_the_distro(box, tmp_path):
    wsl_box(box, tmp_path)
    done = box.run(*QUIET, "--wsl-keepalive", "yes", WSL_DISTRO_NAME="FedoraLinux-45")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "--headless wsl.exe -d FedoraLinux-45 --exec sleep infinity" in done.stdout
    calls = powershell_calls(box)
    assert len(calls) == 2 and "CreateShortcut" in calls[0] and "-d FedoraLinux-45 --exec sleep infinity" in calls[0]
    assert "Start-Process" in calls[1]


def test_a_distro_name_with_odd_characters_makes_nothing(box, tmp_path):
    wsl_box(box, tmp_path)
    done = box.run(*QUIET, "--wsl-keepalive", "yes", WSL_DISTRO_NAME="Fed'ora")
    assert done.returncode == 0, done.stdout + done.stderr
    assert not powershell_calls(box) and "<your distro name>" in done.stdout and "wsl -l" in done.stdout


def test_wsl_voice_with_the_mic_hold_installs_both_files(box, tmp_path):
    wsl_box(box, tmp_path)
    done = box.run(*QUIET, "--wsl-keepalive", "no", "--wsl-voice", "yes", "--wsl-mic-hold", "yes")
    assert done.returncode == 0, done.stdout + done.stderr
    calls = box.calls()
    assert "sudo dnf install -y pipewire pipewire-utils wireplumber pulseaudio-utils ffmpeg-free" in calls
    assert (box.home / ".config/pipewire/pipewire.conf.d/50-wslg.conf").read_text() == (REPO / "scripts/wsl/50-wslg.conf").read_text()
    assert (box.home / ".config/systemd/user/wslg-mic-hold.service").read_text() == (REPO / "scripts/wsl/wslg-mic-hold.service").read_text()
    dropin = box.home / ".config/systemd/user/pipewire.service.d/50-wait-wslg.conf"
    assert dropin.read_text() == (REPO / "scripts/wsl/pipewire-wait-wslg.conf").read_text()
    assert calls.index("systemctl --user daemon-reload") < calls.index("systemctl --user enable --now pipewire.socket pipewire.service wireplumber.service")
    assert "systemctl --user enable --now pipewire.socket pipewire.service wireplumber.service" in calls
    assert "systemctl --user enable --now wslg-mic-hold.service" in calls
    assert not powershell_calls(box)


def test_wsl_voice_without_the_mic_hold_says_how_to_add_it_later(box, tmp_path):
    wsl_box(box, tmp_path)
    done = box.run(*QUIET, "--wsl-keepalive", "no", "--wsl-voice", "yes", "--wsl-mic-hold", "no")
    assert done.returncode == 0, done.stdout + done.stderr
    assert (box.home / ".config/pipewire/pipewire.conf.d/50-wslg.conf").is_file()
    assert not (box.home / ".config/systemd/user/wslg-mic-hold.service").exists()
    assert "systemctl --user enable --now wslg-mic-hold.service" not in box.calls()
    assert "Later: copy scripts/wsl/wslg-mic-hold.service" in done.stdout


def test_an_existing_different_pipewire_conf_is_left_alone(box, tmp_path):
    wsl_box(box, tmp_path)
    conf = box.home / ".config/pipewire/pipewire.conf.d/50-wslg.conf"
    conf.parent.mkdir(parents=True)
    conf.write_text("mine\n")
    done = box.run(*QUIET, "--wsl-keepalive", "no", "--wsl-voice", "yes", "--wsl-mic-hold", "no")
    assert conf.read_text() == "mine\n" and "left as it is" in done.stdout


def test_without_a_terminal_or_yes_the_wsl_questions_default_to_no(box, tmp_path):
    wsl_box(box, tmp_path)
    done = box.run_asking(*QUIET, WSL_DISTRO_NAME="FedoraLinux-45")
    assert done.returncode == 0, done.stdout + done.stderr
    assert not powershell_calls(box) and not any(c.startswith(("sudo", "dnf")) for c in box.calls())
    assert not (box.home / ".config/pipewire").exists()


def test_yes_alone_makes_no_windows_shortcut(box, tmp_path):
    # --yes takes defaults; a Startup item on Windows needs its own --wsl-keepalive yes
    wsl_box(box, tmp_path)
    done = box.run(*QUIET, WSL_DISTRO_NAME="FedoraLinux-45")
    assert done.returncode == 0, done.stdout + done.stderr
    assert not powershell_calls(box) and "--headless wsl.exe -d FedoraLinux-45" in done.stdout


def test_an_existing_different_mic_hold_unit_is_left_alone(box, tmp_path):
    wsl_box(box, tmp_path)
    unit = box.home / ".config/systemd/user/wslg-mic-hold.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("mine\n")
    done = box.run(*QUIET, "--wsl-keepalive", "no", "--wsl-voice", "yes", "--wsl-mic-hold", "yes")
    assert done.returncode == 0, done.stdout + done.stderr
    assert unit.read_text() == "mine\n" and "left as it is" in done.stdout


def test_an_existing_different_pipewire_dropin_is_left_alone(box, tmp_path):
    # the drop-in keeps PipeWire retrying until WSLg's audio socket exists (it can come a minute after the distro)
    wsl_box(box, tmp_path)
    dropin = box.home / ".config/systemd/user/pipewire.service.d/50-wait-wslg.conf"
    dropin.parent.mkdir(parents=True)
    dropin.write_text("mine\n")
    done = box.run(*QUIET, "--wsl-keepalive", "no", "--wsl-voice", "yes", "--wsl-mic-hold", "no")
    assert done.returncode == 0, done.stdout + done.stderr
    assert dropin.read_text() == "mine\n" and "left as it is" in done.stdout
