from pathlib import Path

import pytest

from nova.config import load_config


def test_defaults(tmp_path):
    cfg = load_config(tmp_path / "missing.toml")
    assert cfg.port == 4700
    assert cfg.host == "127.0.0.1"
    assert cfg.boot_brain == "ollama:qwen3.5:9b"
    assert cfg.ollama_url == "http://127.0.0.1:11434"
    assert cfg.num_predict == 300
    assert cfg.claude_bin == "claude"
    assert cfg.claude_models == ("haiku", "sonnet", "opus", "fable")
    assert cfg.prompt_budget == 2500
    assert cfg.vault_include == ("AI Brain",)
    assert cfg.vault_dir is None
    assert cfg.db_path == cfg.data_dir / "nova.db"


def test_file_overrides(tmp_path):
    f = tmp_path / "nova.toml"
    f.write_text(
        """
[server]
port = 4800

[vault]
dir = "~/v"
include = ["A", "B"]

[ollama]
url = "http://127.0.0.1:11500/"

[claude]
bin = "~/bin/claude"
models = ["haiku"]

[brain]
boot = "claude:haiku"
num_predict = 200
"""
    )
    cfg = load_config(f)
    assert cfg.port == 4800
    assert cfg.vault_dir == Path.home() / "v"
    assert cfg.vault_include == ("A", "B")
    assert cfg.boot_brain == "claude:haiku"
    assert cfg.ollama_url == "http://127.0.0.1:11500"
    assert cfg.claude_bin == str(Path.home() / "bin" / "claude")
    assert cfg.claude_models == ("haiku",)
    assert cfg.num_predict == 200


@pytest.mark.parametrize("boot", ["nope", "openai:gpt", "claude:nope", "ollama:", "ollama:--flag", "ollama:a b"])
def test_bad_boot_brain_raises(tmp_path, boot):
    f = tmp_path / "nova.toml"
    f.write_text(f'[brain]\nboot = "{boot}"\n')
    with pytest.raises(ValueError, match="brain"):
        load_config(f)


def test_split_brain_id():
    from nova.config import split_brain_id

    assert split_brain_id("ollama:qwen3.5:9b") == ("ollama", "qwen3.5:9b")
    assert split_brain_id("claude:haiku") == ("claude", "haiku")
    for bad in ("haiku", "x:y", "ollama:", "claude:-p", "ollama:a;b"):
        with pytest.raises(ValueError):
            split_brain_id(bad)


def test_non_loopback_host_rejected(tmp_path):
    f = tmp_path / "nova.toml"
    f.write_text('[server]\nhost = "0.0.0.0"\n')
    with pytest.raises(ValueError, match="loopback"):
        load_config(f)


def test_env_var_names_the_file(tmp_path, monkeypatch):
    f = tmp_path / "nova.toml"
    f.write_text("[server]\nport = 4999\n")
    monkeypatch.setenv("NOVA_CONFIG", str(f))
    assert load_config().port == 4999


def test_navigation_notes_default_and_override(tmp_path):
    assert load_config(tmp_path / "missing.toml").vault_navigation == (
        "hot.md", "_index.md", "_topics.md", "log.md")
    f = tmp_path / "nova.toml"
    f.write_text('[vault]\nnavigation = ["cache.md"]\n')
    assert load_config(f).vault_navigation == ("cache.md",)


def test_opencode_is_found_on_path_else_in_local_bin(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    oc = bin_dir / "opencode"
    oc.write_text("#!/bin/sh\n")
    oc.chmod(0o755)
    monkeypatch.undo()  # the autouse stand-in for the real lookup
    monkeypatch.setenv("PATH", str(bin_dir))
    assert load_config(tmp_path / "missing.toml").runs_opencode_bin == str(oc)
    f = tmp_path / "nova.toml"
    f.write_text('[runs]\nopencode_bin = "/x/oc"\n')
    assert load_config(f).runs_opencode_bin == "/x/oc"  # the override still wins
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert load_config(tmp_path / "missing.toml").runs_opencode_bin == str(Path.home() / ".local" / "bin" / "opencode")


def test_headroom_url_is_off_until_configured(tmp_path):
    assert load_config(tmp_path / "missing.toml").connections_headroom_url is None
    f = tmp_path / "nova.toml"
    f.write_text('[connections]\nheadroom_url = "http://127.0.0.1:8787/health"\n')
    assert load_config(f).connections_headroom_url == "http://127.0.0.1:8787/health"


def test_runs_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    cfg = load_config(tmp_path / "missing.toml")
    assert cfg.runs_workspace == Path.home() / "projects"
    assert cfg.runs_opencode_bin == str(Path.home() / ".local" / "bin" / "opencode")
    assert cfg.runs_opencode_model == "opencode/deepseek-v4.1-flash-free"
    assert cfg.runs_claude_model == "haiku"
    assert cfg.runs_max_parallel == 2
    assert cfg.runs_timeout_minutes == 30 and cfg.runs_max_minutes == 180
    assert cfg.runs_loop_repeat == 3
    assert cfg.runs_dir == cfg.data_dir / "runs"


def test_runs_overrides(tmp_path):
    f = tmp_path / "nova.toml"
    f.write_text('[runs]\nworkspace = "~/w"\nopencode_bin = "/x/oc"\nopencode_model = "opencode/m"\n'
                 'claude_model = "sonnet"\nmax_parallel = 1\ntimeout_minutes = 5\nmax_minutes = 60\n')
    cfg = load_config(f)
    assert (cfg.runs_workspace, cfg.runs_opencode_bin, cfg.runs_opencode_model) == (
        Path.home() / "w", "/x/oc", "opencode/m")
    assert (cfg.runs_claude_model, cfg.runs_max_parallel, cfg.runs_timeout_minutes, cfg.runs_max_minutes) == (
        "sonnet", 1, 5, 60)


def test_loop_repeat(tmp_path):
    f = tmp_path / "nova.toml"
    for text, want in (("5", 5), ("0", 0)):
        f.write_text(f"[runs]\nloop_repeat = {text}\n")
        assert load_config(f).runs_loop_repeat == want
    for bad in ("1", "-1", '"3"', "true"):
        f.write_text(f"[runs]\nloop_repeat = {bad}\n")
        with pytest.raises(ValueError, match=r"runs\.loop_repeat"):
            load_config(f)


def test_known_questions(tmp_path):
    assert load_config(tmp_path / "missing.toml").known_questions == ()
    f = tmp_path / "nova.toml"
    f.write_text('[[known_question]]\nask = "nova vs homeAssistant?"\n'
                 'notes = ["AI Brain/Repos/nova.md", "AI Brain/Repos/home-assistant-client.md"]\n')
    assert load_config(f).known_questions == (
        ("nova vs homeAssistant?", ("AI Brain/Repos/nova.md", "AI Brain/Repos/home-assistant-client.md"), "brain"),)


def test_nothing_outside_novas_own_folders_by_default(tmp_path):
    cfg = load_config(tmp_path / "none.toml")
    assert cfg.env_file is None and cfg.runs_local_agent is None
    assert cfg.token_path == cfg.data_dir / "secret" and cfg.auth_headers == ("X-Nova-Token",)
    assert cfg.review_queue_dir == cfg.data_dir / "review-queue"
    assert cfg.jev_dirs == (cfg.data_dir / "jev",) and cfg.limit_markers == (cfg.data_dir / "claude-limit-until",)


def test_machine_paths_are_settings(tmp_path):
    f = tmp_path / "n.toml"
    f.write_text('[jev]\nenv_file = "~/old/tools.env"\n[runs]\nlocal_agent = "~/old/agent.py"\n')
    cfg = load_config(f)
    home = Path.home()
    assert cfg.env_file == home / "old/tools.env" and cfg.runs_local_agent == str(home / "old/agent.py")


@pytest.mark.parametrize("toml, key", [
    ('[memory]\nhistory_db = "~/old/runs.db"\n', "memory.history_db"),
    ('[auth]\ntoken_file = "~/old/secret"\n', "auth.token_file"),
    ('[auth]\ntoken_headers = ["X-Old-Token"]\n', "auth.token_headers"),
    ('[review]\nqueue_dir = "~/old/review-queue"\n', "review.queue_dir"),
    ('[jev]\nlog_dirs = ["~/old/jev"]\n', "jev.log_dirs"),
    ('[runs]\nlimit_files = ["~/old/claude-limit-until"]\n', "runs.limit_files"),
    ('[runs.env]\nOLD_RUN_ID = "nova-{run_id}"\n', "runs.env"),
])
def test_removed_keys_fail_loudly(tmp_path, toml, key):
    f = tmp_path / "n.toml"
    f.write_text(toml)
    with pytest.raises(ValueError, match=key.replace(".", r"\.") + r" was removed .*delete it from nova\.toml"):
        load_config(f)


def test_pin_cursor_codex_settings(tmp_path):
    f = tmp_path / "nova.toml"
    f.write_text('[runs]\npin = "cursor"\n[cursor]\nbin = "/x/agent"\nmodels = ["auto", "gpt-5"]\n'
                 '[codex]\nbin = "/x/codex"\nmodels = ["gpt-5-codex"]\n')
    cfg = load_config(f)
    assert (cfg.runs_pin, cfg.cursor_bin, cfg.cursor_explicit) == ("cursor", "/x/agent", True)
    assert cfg.cursor_models == ("auto", "gpt-5") and cfg.codex_models == ("gpt-5-codex",)
    assert (cfg.codex_bin, cfg.codex_explicit) == ("/x/codex", True)
    plain = load_config(tmp_path / "missing.toml")
    assert plain.runs_pin is None and plain.cursor_models == ("auto",) and plain.codex_models == ()
    assert not plain.cursor_explicit and not plain.codex_explicit


def test_unknown_pin_is_refused(tmp_path):
    f = tmp_path / "nova.toml"
    f.write_text('[runs]\npin = "gemini"\n')
    with pytest.raises(ValueError, match="gemini"):
        load_config(f)


def test_llamacpp_server_is_off_until_configured(tmp_path):
    assert load_config(tmp_path / "missing.toml").llamacpp_url == ""
    path = tmp_path / "nova.toml"
    path.write_text('[llamacpp]\nurl = "http://127.0.0.1:8092/"\n[brain]\nboot = "llamacpp:qwen4"\n')
    cfg = load_config(path)
    assert (cfg.llamacpp_url, cfg.boot_brain) == ("http://127.0.0.1:8092", "llamacpp:qwen4")
    path.write_text('[brain]\nboot = "llamacpp:qwen4"\n')
    with pytest.raises(ValueError, match=r"\[llamacpp\] url is not set"):
        load_config(path)
