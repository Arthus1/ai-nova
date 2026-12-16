"""Tests for the skill-folder gates in nova_hooks.py (run: uv run pytest agents)."""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nova_hooks as h  # noqa: E402

SK = "~/.claude/" + "skills"


def denied(result: dict | None) -> bool:
    return bool(result) and result["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_write_into_skills_is_denied():
    assert denied(h.skill_write_gate(f"echo x > {SK}/foo/SKILL.md"))
    assert denied(h.skill_write_gate(f"rm -rf {SK}/foo"))
    assert denied(h.skill_write_gate(f"cd /tmp && mv a {SK}/foo"))
    assert denied(h.skill_write_gate(f"find {SK} -name x -delete"))
    assert denied(h.skill_write_gate(f"cp -r x $HOME/.claude/skills-archive/y"))
    # cd into the skills folder does not let a later write slip through without naming it
    assert denied(h.skill_write_gate(f"cd {SK} && rm -rf foo"))
    assert denied(h.skill_write_gate(f"cd {SK} && echo x > foo/SKILL.md"))  # relative redirect after cd
    # cd to a parent folder, home, or somewhere unknown, then a relative path into skills
    assert denied(h.skill_write_gate("cd ~/.claude && rm -rf skills/x"))
    assert denied(h.skill_write_gate("cd && rm -rf .claude/skills/x"))
    assert denied(h.skill_write_gate("cd $WHERE && rm -rf skills"))
    assert denied(h.skill_write_gate(f"D={SK}/foo rm -rf $D"))
    # writes hidden in substitutions, pipes and "read-only" tools used to write
    assert denied(h.skill_write_gate(f"echo $(rm -rf {SK}/x)"))
    assert denied(h.skill_write_gate(f"cd {SK} && echo $(rm -rf x)"))
    assert denied(h.skill_write_gate(f"ls {SK} | xargs rm -rf"))
    assert denied(h.skill_write_gate(f"sed -i s/a/b/ {SK}/x/SKILL.md"))
    assert denied(h.skill_write_gate(f"awk '{{print > \"o\"}}' {SK}/x/SKILL.md"))
    assert denied(h.skill_write_gate(f"sort -o {SK}/x/SKILL.md a"))
    assert denied(h.skill_write_gate(f"cd {SK} && curl -sO https://x/y"))
    assert denied(h.skill_write_gate(f"python3 -c 'import shutil; shutil.rmtree(\"x\")' {SK}"))
    assert denied(h.skill_write_gate(f"git -C {SK} checkout -- ."))
    # only a skill's own scripts/ in the active folder may run
    assert denied(h.skill_write_gate(f"bash {SK}/x/evil.sh"))
    assert denied(h.skill_write_gate("bash ~/.claude/skills-quarantine/x/scripts/run.sh"))
    assert denied(h.skill_write_gate(f"bash {SK}/x/scripts/../../y/evil.sh"))


def test_the_lifecycle_planner_runs_and_inline_file_reads_do_not():
    # skill-lifecycle must use its own script: inline Python that opens files is refused
    assert h.skill_write_gate(f"python3 {SK}/skill-lifecycle/scripts/lifecycle.py") is None
    assert h.skill_write_gate(f"python3 {SK}/skill-lifecycle/scripts/lifecycle.py", os.path.expanduser("~")) is None
    assert denied(h.skill_write_gate(f"python3 -c 'print(open(\"x\").read())' {SK}/x/SKILL.md"))


def test_parent_folder_reads_pass_but_relative_writes_into_skills_dont():
    # from home (a parent of the skills folder) only a path naming skills, a glob or a variable can reach it
    assert h.skill_write_gate(f"cd ~ && python3 -m json.tool ~/.claude/settings.json && ls {SK}") is None
    assert denied(h.skill_write_gate(f"cd {os.path.expanduser('~')} && rm -rf */skills"))
    assert h.skill_write_gate("cd /home/tester-else && rm -rf */skills") is None  # not above our skills
    assert denied(h.skill_write_gate("cd ~/.claude && echo x > skills/x/SKILL.md"))
    # awk: a `|` or `>` in a regex or comparison is a read; print > / | and getline from a command are not
    assert h.skill_write_gate(f"awk '/^## A|^## B/{{p=1}} $2 > 3 {{print}}' {SK}/x/SKILL.md") is None
    assert denied(h.skill_write_gate(f"awk '{{printf \"%s\", $0 | \"sh\"}}' {SK}/x/SKILL.md"))
    assert denied(h.skill_write_gate(f"awk 'BEGIN{{\"rm -rf x\" | getline}}' {SK}/x/SKILL.md"))
    # shell built-ins inside loops
    assert h.skill_write_gate(
        f"cd {SK} && for d in */; do d=${{d%/}}; if [ ! -f \"$d/SKILL.md\" ]; then echo $d; continue; fi; done"
    ) is None
    assert h.skill_write_gate(f"ls {SK} | while read p; do test -e \"{SK}/$p\" && echo ok; done") is None
    # xargs is judged by what it runs; output to a file outside skills is fine
    assert h.skill_write_gate(f"ls -d {SK}/*/ | xargs -n1 basename | sort > /tmp/dream_disk.txt") is None
    assert denied(h.skill_write_gate(f"ls -d {SK}/*/ | xargs -I{{}} rm -rf {{}}"))


def test_process_inspection_from_home_is_a_read():
    # cwd=home is a parent of the skills folder, so `$var` args count as reachable and every
    # non-read-only command is denied: `ps` (not on the read-only list) blocked a plain pid lookup.
    home = os.path.expanduser("~")
    assert h.skill_write_gate("ps -o pid,ppid,args -p $p --no-headers", home) is None
    assert h.skill_write_gate("ppid=$(ps -o ppid= -p $p | tr -d ' '); ps -o pid,args -p $ppid", home) is None
    assert h.skill_write_gate("pgrep -af opencode && pstree -p $p && ss -ltnp", home) is None


def test_read_only_probes_from_home_pass():
    """A read-only process/unit probe with $(…), blocked from home until 2026-11-19."""
    home = os.path.expanduser("~")
    assert h.skill_write_gate(
        'ps -o pid,ppid,user,cmd -p 2165 ; echo "---cwd---" ; ls -l /proc/2165/cwd 2>&1 ; '
        'echo "---unit---" ; systemctl --user status $(systemctl --user list-units --type=service '
        "--no-pager --plain 2>/dev/null | awk '{print $1}' | grep -iE 'status|sysmon|monitor') "
        "2>&1 | head -20",
        home,
    ) is None
    assert h.skill_write_gate("sqlite3 -readonly -header ~/x.db 'select 1'", home) is None
    assert h.skill_write_gate("journalctl --user -u x -n 20 --no-pager", home) is None
    assert h.skill_write_gate('curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:4700/api/x', home) is None


def test_state_changing_variants_are_not_read_only():
    assert not h._readonly_use("systemctl", ["systemctl", "--user", "restart", "x"])
    assert not h._readonly_use("systemctl", ["systemctl", "daemon-reexec"])
    assert h._readonly_use("systemctl", ["systemctl", "--user", "status", "x"])
    assert not h._readonly_use("journalctl", ["journalctl", "--vacuum-size=100M"])
    assert not h._readonly_use("journalctl", ["journalctl", "--rotate"])
    assert not h._readonly_use("sqlite3", ["sqlite3", "~/x.db", "insert into t values (1)"])
    assert not h._readonly_use("sqlite3", ["sqlite3", "-readonly", "-cmd", "attach 'y' as b", "~/x.db", "select 1"])
    assert not h._readonly_use("curl", ["curl", "-o", "/tmp/x", "http://127.0.0.1:1/"])
    # inside a skills folder every non-read-only command still needs the API
    cwd = os.path.expanduser(SK)
    assert denied(h.skill_write_gate("systemctl --user restart x", cwd))
    assert denied(h.skill_write_gate("sqlite3 ~/x.db 'insert into t values (1)'", cwd))
    assert h.skill_write_gate("systemctl --user status x", cwd) is None


def test_session_started_inside_skills_is_guarded():
    cwd = os.path.expanduser(SK)
    assert denied(h.skill_write_gate("rm -rf x", cwd))
    assert denied(h.skill_write_gate("echo x > dream/SKILL.md", cwd))
    assert h.skill_write_gate("ls dream", cwd) is None
    assert h.skill_write_gate("npm test", os.path.expanduser("~/projects/x")) is None


def test_read_only_and_unrelated_commands_pass():
    assert h.skill_write_gate(f"ls {SK}") is None
    assert h.skill_write_gate(f"cd {SK} && grep -rl --include=SKILL.md '^name:' . | wc -l") is None
    assert h.skill_write_gate(f"cd {SK} && find . -name SKILL.md -mtime +7 | head") is None
    assert h.skill_write_gate(f"grep -r name: {SK} | head") is None
    assert h.skill_write_gate(f"grep -rln 'a\\|b' . {SK} 2>/dev/null | grep -v x | head") is None
    assert h.skill_write_gate(f"cat {SK}/foo/SKILL.md > /tmp/copy.md") is None
    assert h.skill_write_gate("cd /tmp && python3 script.py > out.txt") is None
    # a scratch folder that merely contains ".claude/skills" in its path is not protected
    assert h.skill_write_gate("rm -rf /tmp/test/.claude/skills/x") is None
    # cd somewhere unrelated does not make later commands count as inside skills
    assert h.skill_write_gate(f"cd /tmp && rm -rf x; ls {SK}") is None
    assert h.skill_write_gate(f"cd ~/projects/app && npx tsc --noEmit; ls {SK}") is None


def test_real_read_only_commands_from_agent_runs_pass():
    """Commands the dream / health-check runs were blocked on (2026-10-28)."""
    assert h.skill_write_gate(f"bash {SK}/dream/scripts/memory-audit.sh 2>&1 | head -120") is None
    assert h.skill_write_gate(f"sed -n 1,20p {SK}/dream/SKILL.md") is None
    assert h.skill_write_gate(f"git -C {SK} log --oneline -3") is None
    assert h.skill_write_gate(
        f"cd {SK} && for s in a b; do echo \"## $s ($(wc -l < $s/SKILL.md))\"; grep -n x $s/SKILL.md | head; done"
    ) is None
    assert h.skill_write_gate(
        f"cd {SK} && grep -l '^status: draft' */SKILL.md 2>/dev/null; for f in */SKILL.md; do "
        "d=$(awk '/^description:/{flag=1; next} flag && /^  /{print; exit}' \"$f\"); "
        "[ ${#d} -lt 80 ] && echo \"$f\"; done; T=$(cat ~/.local/share/x/secret 2>/dev/null); "
        "curl -s -H \"X-Nova-Token: $T\" http://127.0.0.1:4700/api/skills | "
        "python3 -c \"import sys,json; [print(s.get('id')) for s in json.load(sys.stdin)]\" 2>&1 | head -30"
    ) is None
    # health-check follow-up (2026-11-18): jevq only reads its input and asks Jev
    assert h.skill_write_gate(
        'jevq check --question "Is it safe to archive the local skills that duplicate a plugin?" '
        "--file /dev/null 2>&1 | head -5"
    ) is None
    assert h.skill_write_gate(f"jevq find --goal 'the name line' --file {SK}/dream/SKILL.md") is None


def test_edit_gate():
    home = os.path.expanduser("~")
    assert denied(h.skill_path_gate({"file_path": f"{home}/.claude/skills/foo/SKILL.md"}))
    assert denied(h.skill_path_gate({"file_path": f"{home}/.claude/skills-quarantine/x/SKILL.md"}))
    assert h.skill_path_gate({"file_path": f"{home}/projects/x/.claude/skills/y/SKILL.md"}) is None
    assert h.skill_path_gate({"file_path": "/tmp/notes.md"}) is None


# ── where the skills API lives: NOVA, at the address its config gives ──────────

def _linked_skill(tmp_path, monkeypatch):
    """A skills folder with one linked skill: (the link, the real folder it leads to)."""
    skills = tmp_path / "claude" / "skills"
    real = tmp_path / "elsewhere" / "linked"
    skills.mkdir(parents=True)
    real.mkdir(parents=True)
    (skills / "linked").symlink_to(real)
    monkeypatch.setattr(h, "SKILL_DIRS", [skills])
    return skills / "linked", real


def test_a_linked_skills_real_folder_is_gated_for_shell_writes(tmp_path, monkeypatch):
    link, real = _linked_skill(tmp_path, monkeypatch)
    assert denied(h.skill_write_gate(f"echo x >> {real}/SKILL.md"))
    assert denied(h.skill_write_gate(f"rm -rf {real}"))
    assert denied(h.skill_write_gate(f"cd {real} && echo x > SKILL.md"))
    assert denied(h.skill_write_gate("echo x > SKILL.md", str(real)))
    assert denied(h.skill_write_gate(f"echo x >> {link}/SKILL.md"))
    assert h.skill_write_gate(f"cat {real}/SKILL.md") is None
    assert h.skill_write_gate(f"echo x > {real.parent}/other/notes.md") is None


def test_a_linked_skill_is_gated_for_edits_by_its_name_and_its_real_folder(tmp_path, monkeypatch):
    link, real = _linked_skill(tmp_path, monkeypatch)
    assert denied(h.skill_path_gate({"file_path": f"{link}/SKILL.md"}))
    assert denied(h.skill_path_gate({"file_path": f"{real}/SKILL.md"}))
    assert denied(h.skill_path_gate({"file_path": f"{real}/scripts/run.sh"}))
    assert h.skill_path_gate({"file_path": f"{real.parent}/other/notes.md"}) is None


def test_a_missing_skills_folder_does_not_break_the_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(h, "SKILL_DIRS", [tmp_path / "none" / "skills"])
    assert h.skill_write_gate("echo x > /tmp/notes.md") is None
    assert h.skill_path_gate({"file_path": "/tmp/notes.md"}) is None


def test_skills_url_is_novas(tmp_path, monkeypatch):
    assert h.skills_url() == "http://127.0.0.1:4700"
    config = tmp_path / "nova.toml"
    config.write_text("[server]\nport = 4799\n")
    monkeypatch.setenv("NOVA_CONFIG", str(config))
    assert h.skills_url() == "http://127.0.0.1:4799"
    assert "POST http://127.0.0.1:4799/api/skills/manage" in h.skill_gate_msg()


def test_a_web_address_is_not_a_path_into_skills():
    # NOVA run r-d7a3a4 (2026-11-25): the "?" in a YouTube link was read as a glob, so mpv was blocked
    home = str(h.HOME)
    link = "https://www.youtube.com/watch?v=bWXazVhlyxQ"
    for cmd in (f'nohup mpv --no-video "{link}" >/tmp/mpv.log 2>&1 &',
                f'mpv --no-video "{link}" & echo launched',
                f'systemd-run --user --unit=x --collect mpv --no-video "{link}"',
                f'curl -s "{link}&list=a*b" -o /tmp/page.html'):
        assert not denied(h.skill_write_gate(cmd, cwd=home)), cmd
    # a link does not excuse a real write into the skills folders
    inside = str(h.SKILL_DIRS[0])
    assert denied(h.skill_write_gate(f'curl -s "{link}" -o x/SKILL.md', cwd=inside))
    assert denied(h.skill_write_gate(f'curl -s "{link}" -o {inside}/x/SKILL.md', cwd=home))
    assert denied(h.skill_write_gate("cp /tmp/a sk*lls/x", cwd=str(h.CLAUDE_HOME)))


def test_restart_guard_blocks_novas_services_inside_a_run(monkeypatch):
    monkeypatch.setenv("NOVA_RUN_ID", "r-1")
    for cmd in ("systemctl --user restart nova nova-runner",
                "systemctl --user stop nova-runner.service",
                "cd /x && uv run pytest -q; /usr/bin/systemctl --user try-restart nova",
                "systemctl --user kill nova-runner",
                "systemctl --user restart 'nova*'",
                "sudo systemctl restart nova",
                'bash -c "systemctl --user restart nova-runner"',
                "echo $(systemctl --user restart nova)"):
        assert denied(h.restart_guard(cmd)), cmd


def test_restart_guard_leaves_everything_else_alone(monkeypatch):
    monkeypatch.setenv("NOVA_RUN_ID", "r-1")
    for cmd in ("systemctl --user status nova nova-runner",
                "systemctl --user restart headroom-proxy",
                "systemctl --user start nova",
                "journalctl --user -u nova-runner -n 50",
                "echo 'systemctl --user restart nova'",
                "grep -rn 'restart nova' docs"):
        assert h.restart_guard(cmd) is None, cmd


def test_restart_guard_reads_a_here_document_as_text_unless_a_shell_runs_it(monkeypatch):
    monkeypatch.setenv("NOVA_RUN_ID", "r-1")
    stop = "systemctl --user restart nova"
    notes = f"Then restart:\n\n{stop} nova-runner\n"
    for cmd in (f"cat > /tmp/notes.md <<'EOF'\n{notes}EOF\ncd /x && gh release create v1 --notes-file /tmp/notes.md",
                f"cat > /tmp/notes.md <<EOF\n{notes}EOF\ncat /tmp/notes.md",
                f'cat <<-"END" > /tmp/notes.md\n\t{notes}\tEND\necho done',
                f"git commit -F - <<EOF\n{notes}EOF",
                f"cat > /tmp/n.md <<'EOF'\nRun $({stop}) by hand\nEOF",  # quoted end word: nothing is filled in
                f"cat > /tmp/notes.md <<'EOF'\n{notes}EOF\nbash scripts/release.sh",  # another script, a later line
                f"cat > /tmp/notes.md <<'EOF'\n{notes}EOF\nsource venv/bin/activate\n. ./env.sh",
                f"cat > /tmp/notes.md <<'EOF'\nuse eval with care\n{notes}EOF\ngrep eval /tmp/notes.md"):
        assert h.restart_guard(cmd) is None, cmd
    for cmd in (f"bash <<'EOF'\n{notes}EOF",
                f"cat <<EOF | sh\n{notes}EOF",
                f"sudo /bin/bash -s <<EOF\n{notes}EOF",
                f"dash <<EOF\n{notes}EOF",
                f"source /dev/stdin <<EOF\n{notes}EOF",
                f"bash \\\n<<EOF\n{notes}EOF",  # the opening line is continued
                f"x=$(cat <<EOF\n{notes}EOF\n); eval \"$x\"",
                f"cat > /tmp/x <<'EOF'\n{stop}\nEOF\neval \"$(cat /tmp/x)\"",
                f"cat > /tmp/notes.md <<EOF\n{notes}EOF\n{stop}",  # after the text
                f"echo '<<EOF'\n{stop}\nEOF",  # no here-document: the << is quoted
                f"echo \\<<EOF\n{stop}\nEOF",  # nor here: the < is escaped
                f"ls # see <<EOF\n{stop}\nEOF",  # nor in a comment
                f"x=$((1<<2))\n{stop}",  # a shift, and a body that never ends is no here-document
                f"cat <<EOF\n{notes}",
                f"cat <<EOF\n$({stop})\nEOF",  # unquoted end word: the shell runs what is in $(…)
                f"git commit -F - <<EOF\ndon't `{stop}`\nEOF",
                f"cat > /tmp/x.sh <<EOF\n{stop}\nEOF\nbash /tmp/x.sh",  # written, then run
                f"cat > x.sh <<'EOF'\n{stop}\nEOF\nchmod +x x.sh && ./x.sh"):
        assert h.restart_guard(cmd), cmd


def test_restart_guard_is_off_outside_a_run():
    assert h.restart_guard("systemctl --user restart nova nova-runner") is None
