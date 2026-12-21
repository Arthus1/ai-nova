import json
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from nova import runs
from nova.backends import RunRefused, agent_command, build_prompt, declared_window, pick_backend, usage_limit, valid_model
from nova.config import Config
from nova.store import open_db


@pytest.fixture
def cfg(tmp_path):
    oc = tmp_path / "opencode"
    oc.write_text("#!/bin/sh\n")
    oc.chmod(0o755)
    return Config(data_dir=tmp_path / "data", claude_bin="/bin/claude", runs_opencode_bin=str(oc))


@pytest.fixture
def db(tmp_path):
    return open_db(tmp_path / "nova.db")


def make(db, **kw):
    kw.setdefault("prompt", "do the thing")
    return runs.create_run(db, **kw)


def after(argv, flag):
    return argv[argv.index(flag) + 1]


@pytest.mark.parametrize("choice,model,session,expected", [
    ("claude", None, None, "claude"),
    ("opencode", None, None, "opencode"),
    ("ollama", "qwen3.5:9b", None, "ollama"),
    ("auto", None, None, "opencode"),
    ("auto", "haiku", None, "claude"),
    ("auto", "claude-sonnet-5-5", None, "claude"),
    ("auto", None, "b68390b4-fc45-4fb1-8214-0b6a07d2b290", "claude"),
    ("auto", None, "ses_abc", "opencode"),
])
def test_pick_backend_table(cfg, db, choice, model, session, expected):
    run = make(db, backend_choice=choice, model_choice=model, session_id=session)
    assert pick_backend(run, cfg) == expected


def test_auto_without_opencode_is_claude(cfg, db):
    assert pick_backend(make(db), replace(cfg, runs_opencode_bin="/nope/opencode")) == "claude"


def test_claude_argv_agent_and_ask(cfg, db, tmp_path):
    argv, _ = agent_command(make(db, backend_choice="claude", model_choice="sonnet"), "claude", cfg, tmp_path)
    assert argv[:2] == ["/bin/claude", "-p"]
    assert after(argv, "--output-format") == "stream-json"
    assert "--verbose" in argv and "--include-partial-messages" in argv
    assert after(argv, "--model") == "sonnet"
    assert after(argv, "--permission-mode") == "bypassPermissions"
    assert after(argv, "--fallback-model") == "haiku"
    ask, _ = agent_command(make(db, backend_choice="claude", mode="ask"), "claude", cfg, tmp_path)
    assert after(ask, "--permission-mode") == "plan"
    assert after(ask, "--model") == "haiku"   # runs_claude_model default


def test_claude_resume_and_no_fallback_for_haiku(cfg, db, tmp_path):
    argv, _ = agent_command(make(db, backend_choice="claude", session_id="sess-1"), "claude", cfg, tmp_path)
    assert after(argv, "--resume") == "sess-1"
    assert "--fallback-model" not in argv


def test_going_back_forks_the_resumed_claude_session_at_an_answer(cfg, db, tmp_path):
    at = "11111111-2222-4333-8444-555555555555"
    back = make(db, backend_choice="claude", session_id="sess-1", resume_at=at)
    argv, _ = agent_command(back, "claude", cfg, tmp_path)
    assert argv[argv.index("--resume"):][:4] == ["--resume", "sess-1", "--resume-session-at", at]
    assert "--fork-session" in argv
    for run in (make(db, backend_choice="claude", resume_at=at),  # no session to resume: nothing to cut
                make(db, backend_choice="claude", session_id="sess-1", resume_at="--flag"),
                make(db, backend_choice="claude", session_id="sess-1")):
        argv, _ = agent_command(run, "claude", cfg, tmp_path)
        assert "--resume-session-at" not in argv and "--fork-session" not in argv
    ollama, _ = agent_command(replace(back, backend_choice="ollama", model_choice="qwen3.5:9b"), "ollama", cfg, tmp_path)
    assert "--fork-session" in ollama


def test_opencode_argv_and_session(cfg, db, tmp_path):
    argv, _ = agent_command(make(db), "opencode", cfg, tmp_path)
    # its errors (e.g. the free usage limit) reach stderr only with --print-logs
    assert argv == [cfg.runs_opencode_bin, "run", "--standalone", "--format", "json", "--print-logs", "--log-level", "error",
                    "-m", "opencode/deepseek-v4.1-flash-free", "--auto"]
    plan, _ = agent_command(make(db, mode="ask", session_id="ses_9", model_choice="opencode/other"),
                            "opencode", cfg, tmp_path)
    assert plan == [cfg.runs_opencode_bin, "run", "--standalone", "--format", "json", "--print-logs", "--log-level", "error",
                    "-m", "opencode/other", "--agent", "plan", "--session", "ses_9"]


def test_a_new_model_keeps_the_session(cfg, db, tmp_path):
    argv, _ = agent_command(make(db, backend_choice="claude", model_choice="opus", session_id="abc-123"),
                            "claude", cfg, tmp_path)
    assert after(argv, "--model") == "opus" and after(argv, "--resume") == "abc-123"
    argv, _ = agent_command(make(db, backend_choice="opencode", model_choice="opencode/other", session_id="ses_7"),
                            "opencode", cfg, tmp_path)
    assert after(argv, "-m") == "opencode/other" and after(argv, "--session") == "ses_7"


def test_claude_session_is_not_passed_to_opencode(cfg, db, tmp_path):
    argv, _ = agent_command(make(db, session_id="b68390b4"), "opencode", cfg, tmp_path)
    assert "--session" not in argv


def test_ollama_env(cfg, db, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "secret-oauth")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-x")
    argv, env = agent_command(make(db, backend_choice="ollama", model_choice="qwen3.5:9b"), "ollama", cfg, tmp_path)
    assert after(argv, "--model") == "qwen3.5:9b" and "--fallback-model" not in argv
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:11434"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "ollama" and env["ANTHROPIC_API_KEY"] == ""
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env


def test_claude_code_on_the_llamacpp_server_follows_the_boot_brain(cfg, db, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "secret-oauth")
    cfg = replace(cfg, llamacpp_url="http://127.0.0.1:8092", boot_brain="llamacpp:qwen4")
    run = make(db, backend_choice="ollama")
    assert model_for(run, "ollama", cfg) == "llamacpp/qwen4"
    argv, env = agent_command(run, "ollama", cfg, tmp_path)
    assert after(argv, "--model") == "qwen4"
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:8092"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "llamacpp" and env["ANTHROPIC_API_KEY"] == ""
    assert env["ENABLE_TOOL_SEARCH"] == "false" and "CLAUDE_CODE_OAUTH_TOKEN" not in env


def test_an_explicit_llamacpp_choice_is_kept_and_an_ollama_model_has_no_tool_search_switch(cfg, db, tmp_path):
    cfg = replace(cfg, llamacpp_url="http://127.0.0.1:8092")
    assert model_for(make(db, model_choice="llamacpp/qwen4"), "ollama", cfg) == "llamacpp/qwen4"
    _, env = agent_command(make(db, backend_choice="ollama", model_choice="qwen3.5:9b"), "ollama", cfg, tmp_path)
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:11434" and "ENABLE_TOOL_SEARCH" not in env


def test_claude_code_on_a_llamacpp_model_is_refused_without_a_server(cfg, db, tmp_path):
    with pytest.raises(RunRefused, match=r"\[llamacpp\] url"):
        agent_command(make(db, backend_choice="ollama", model_choice="llamacpp/qwen4"), "ollama", cfg, tmp_path)


def test_the_memory_pass_follows_a_llamacpp_boot_brain(cfg, db, tmp_path):
    cfg = replace(cfg, runs_local_agent="/bin/agent", llamacpp_url="http://127.0.0.1:8092", boot_brain="llamacpp:qwen4")
    _, env = agent_command(make(db, model_choice="local/ollama"), "local", cfg, tmp_path)
    assert env["LLAMACPP_URL"] == "http://127.0.0.1:8092" and env["LOCAL_MEMORY_MODEL"] == "qwen4"
    _, env = agent_command(make(db, model_choice="local/ollama"), "local", replace(cfg, boot_brain="ollama:x"), tmp_path)
    assert "LLAMACPP_URL" not in env and "LOCAL_MEMORY_MODEL" not in env


def test_opencode_denies_the_question_tool(cfg, db, tmp_path):
    _, env = agent_command(make(db, backend_choice="opencode", model_choice="opencode/deepseek-v4.1-flash-free"),
                           "opencode", cfg, tmp_path)
    assert json.loads(env["OPENCODE_CONFIG_CONTENT"]) == {"permission": {"question": "deny"}}


def test_opencode_ollama_config_has_the_provider_and_the_denied_question(cfg, db, tmp_path):
    _, env = agent_command(make(db, backend_choice="opencode", model_choice="ollama/qwen3.5:9b"),
                           "opencode", cfg, tmp_path, ollama_ctx=lambda name: 8192)
    conf = json.loads(env["OPENCODE_CONFIG_CONTENT"])
    assert conf["permission"] == {"question": "deny"}
    assert conf["provider"]["ollama"]["models"]["qwen3.5:9b"]["limit"] == {"context": 8192, "output": 2048}


def test_claude_env_drops_redirects(cfg, db, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "ollama")
    _, env = agent_command(make(db, backend_choice="claude"), "claude", cfg, tmp_path)
    assert "ANTHROPIC_BASE_URL" not in env and "ANTHROPIC_AUTH_TOKEN" not in env


def test_claude_waits_for_its_background_subagents(cfg, db, tmp_path):
    """Claude Code stops them 10 min after its last turn unless told not to; NOVA has its own limits."""
    _, env = agent_command(make(db, backend_choice="claude"), "claude", cfg, tmp_path)
    assert env["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"] == "0"


def test_run_env_ids(cfg, db, tmp_path):
    run = make(db)
    _, env = agent_command(run, "opencode", cfg, tmp_path)
    assert env["NOVA_RUN_ID"] == run.id and env["NOVA_URL"] == "http://127.0.0.1:4700"
    assert env["PROMPT_FILE"] == str(tmp_path / "prompt")
    assert "PATH" in env


def test_prompt_never_in_argv(cfg, db, tmp_path):
    prompt = '-rf\n"quoted" $(whoami) ' * 50
    run = make(db, prompt=prompt, backend_choice="claude")
    for backend in ("claude", "opencode", "ollama"):
        argv, _ = agent_command(run, backend, cfg, tmp_path)
        assert all("quoted" not in a for a in argv)


@pytest.mark.parametrize("model", ["--help", "a/-b", "a b", "x;rm", "", "-", "ollama/-x"])
def test_invalid_model_refused(cfg, db, tmp_path, model):
    assert not valid_model(model)
    run = make(db, backend_choice="claude", model_choice=model or "--")
    with pytest.raises(RunRefused):
        agent_command(run, "claude", cfg, tmp_path)


def test_valid_models():
    for model in ("haiku", "qwen3.5:9b", "opencode/deepseek-v4.1-flash-free", "ollama/gemma4:12b", "claude-opus-5-5"):
        assert valid_model(model)


def test_skill_named_not_pasted(db):
    assert build_prompt(make(db, prompt="check things", skill="health-check")) == \
        "Use the `health-check` skill.\n\ncheck things"
    assert build_prompt(make(db, prompt="plain")) == "plain"


def test_build_prompt_adds_the_attached_files(db, tmp_path):
    shot = {"id": "a" * 16, "name": "shot.png", "kind": "image", "size": 9, "path": "/u/shot.png"}
    run = make(db, prompt="what is wrong here?", attachments=[shot])
    assert run.attachment_list() == [shot]
    assert build_prompt(run) == (
        "what is wrong here?\n\nAttached files (read the ones given by path with your file-reading tool):\n"
        '<attachment name="shot.png" kind="image" path="/u/shot.png" />')


# -- Cursor and Codex, the pin --------------------------------------------------------

from nova.backends import auth_error, check_pin, model_for  # noqa: E402


def test_cursor_argv_modes_and_resume(cfg, db, tmp_path):
    cfg = replace(cfg, cursor_bin="/bin/cursor-agent")
    argv, _ = agent_command(make(db, backend_choice="cursor"), "cursor", cfg, tmp_path)
    assert argv[:2] == ["/bin/cursor-agent", "-p"]
    assert after(argv, "--output-format") == "stream-json" and "--stream-partial-output" in argv
    assert "--trust" in argv and "--force" in argv and "--mode" not in argv and "--resume" not in argv
    assert after(argv, "--model") == "auto"
    argv, _ = agent_command(make(db, backend_choice="cursor", mode="ask", model_choice="gpt-5"), "cursor", cfg, tmp_path)
    assert "--force" not in argv and after(argv, "--mode") == "ask" and after(argv, "--model") == "gpt-5"
    argv, _ = agent_command(make(db, backend_choice="cursor", session_id="s-1"), "cursor", cfg, tmp_path)
    assert after(argv, "--resume") == "s-1"
    # a session of another backend is not Cursor's to resume
    argv, _ = agent_command(make(db, backend_choice="auto", session_id="s-1"), "cursor", cfg, tmp_path)
    assert "--resume" not in argv


def test_codex_argv_modes_and_resume(cfg, db, tmp_path):
    cfg = replace(cfg, codex_bin="/bin/codex")
    argv, _ = agent_command(make(db, backend_choice="codex"), "codex", cfg, tmp_path)
    assert argv[:4] == ["/bin/codex", "exec", "--json", "--skip-git-repo-check"]
    assert "-m" not in argv and after(argv, "--sandbox") == "workspace-write" and argv[-1] == "-"
    argv, _ = agent_command(make(db, backend_choice="codex", mode="ask", model_choice="gpt-5-codex"), "codex", cfg,
                            tmp_path)
    assert after(argv, "--sandbox") == "read-only" and after(argv, "-m") == "gpt-5-codex"
    argv, _ = agent_command(make(db, backend_choice="codex", session_id="t-1"), "codex", cfg, tmp_path)
    assert argv[-3:] == ["resume", "t-1", "-"]


def test_cursor_and_codex_ignore_another_backends_model(cfg, db):
    run = make(db, model_choice="opencode/deepseek-v4.1-flash-free")
    assert model_for(run, "cursor", cfg) == "auto" and model_for(run, "codex", cfg) == ""


def test_explicit_cursor_and_codex_are_honoured_but_auto_never_picks_them(cfg, db):
    assert pick_backend(make(db, backend_choice="cursor"), cfg) == "cursor"
    assert pick_backend(make(db, backend_choice="codex"), cfg) == "codex"
    assert pick_backend(make(db), cfg) == "opencode"


def test_auth_errors_say_how_to_log_in():
    assert "cursor-agent login" in auth_error("cursor", "Error: Authentication required. Please run 'agent login'")
    assert "codex login" in auth_error("codex", "Not logged in. Run `codex login` or set OPENAI_API_KEY")
    assert auth_error("cursor", "something else") is None and auth_error("opencode", "not logged in") is None
    assert "run `claude` once" in auth_error("claude", "Not logged in · Please run /login")
    assert auth_error("claude", "To log in to the site, use the login form") is None


def test_pin_decides_every_run_except_the_memory_pass(cfg, db):
    pinned = replace(cfg, runs_pin="codex")
    assert pick_backend(make(db), pinned) == "codex"
    assert pick_backend(make(db, backend_choice="claude", model_choice="haiku"), pinned) == "codex"
    assert pick_backend(make(db, model_choice="local/ollama"), pinned) == "local"


def test_pin_refuses_another_explicit_backend(cfg):
    pinned = replace(cfg, runs_pin="opencode")
    check_pin(pinned, "auto")
    check_pin(pinned, "opencode")
    check_pin(cfg, "claude")
    with pytest.raises(RunRefused, match="this machine runs every agent on opencode"):
        check_pin(pinned, "claude")


# -- sessions, secrets, models: review fixes ---------------------------------------------

from nova.backends import listed_model, resume_id, valid_session  # noqa: E402


@pytest.mark.parametrize("sid,ok", [("c1b2f3a4-0000-4000-8000-00000000cafe", True), ("ses_abc", True), ("t:1.2", True),
                                    ("-x", False), ("--flag", False), ("a b", False), ("", False), ("../x", False)])
def test_valid_session(sid, ok):
    assert valid_session(sid) is ok


@pytest.mark.parametrize("backend", ["claude", "cursor", "codex", "opencode"])
@pytest.mark.parametrize("sid", ["-x", "--flag"])
def test_a_flag_shaped_session_is_never_passed(cfg, db, tmp_path, backend, sid):
    run = make(db, backend_choice=backend, session_id=sid)
    argv, _ = agent_command(run, backend, cfg, tmp_path)
    assert sid not in argv
    assert resume_id(run, backend)[0] is None and resume_id(run, backend)[1]


def test_claude_resumes_a_good_session_only_when_it_owns_it(cfg, db, tmp_path):
    argv, _ = agent_command(make(db, backend_choice="claude", session_id="abc-1"), "claude", cfg, tmp_path)
    assert after(argv, "--resume") == "abc-1"
    # pin=claude must never get a Cursor session
    argv, _ = agent_command(make(db, backend_choice="cursor", session_id="abc-1"), "claude", cfg, tmp_path)
    assert "--resume" not in argv
    run = make(db, backend_choice="codex", session_id="abc-1")
    assert "belongs to codex" in resume_id(run, "cursor")[1]


def test_codex_never_resumes_read_only(cfg, db, tmp_path):
    run = make(db, backend_choice="codex", mode="ask", session_id="t-1")
    argv, _ = agent_command(run, "codex", cfg, tmp_path)
    assert "resume" not in argv and after(argv, "--sandbox") == "read-only"
    assert "read-only" in resume_id(run, "codex")[1]


def test_other_agents_get_no_claude_or_jev_secrets(cfg, db, tmp_path, monkeypatch):
    for key in ("CLAUDE_CODE_OAUTH_TOKEN", "TYPESAFE_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(key, "secret")
    for backend in ("cursor", "codex", "opencode"):
        _, env = agent_command(make(db, backend_choice=backend), backend, cfg, tmp_path)
        assert not {"CLAUDE_CODE_OAUTH_TOKEN", "TYPESAFE_API_KEY", "ANTHROPIC_API_KEY"} & set(env)
    _, env = agent_command(make(db, backend_choice="claude"), "claude", cfg, tmp_path)
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "secret" and "ANTHROPIC_API_KEY" not in env


@pytest.mark.parametrize("model", ["haiku", "sonnet", "opus", "fable", "claude-sonnet-5-5"])
def test_cursor_and_codex_do_not_get_a_claude_model(cfg, db, model):
    run = make(db, model_choice=model)
    assert model_for(run, "cursor", cfg) == "auto" and model_for(run, "codex", cfg) == ""


@pytest.mark.parametrize("line,ok", [("opencode/deepseek-v4.1-flash-free", True), ("anthropic/claude-x:1", True),
                                     ("/usr/bin/opencode", False), ("https://example.com/a", False),
                                     ("--x/y", False), ("plain", False), ("a b/c", False)])
def test_opencode_model_lines(line, ok):
    assert listed_model(line) is ok


def test_fable_is_a_claude_model(cfg, db):
    run = make(db, model_choice="fable")
    assert pick_backend(run, cfg) == "claude" and model_for(run, "claude", cfg) == "fable"
    argv, _ = agent_command(run, "claude", cfg, cfg.runs_dir)
    assert argv[argv.index("--model") + 1] == "fable"


def test_opencode_llamacpp_config_points_opencode_at_the_server(cfg, db, tmp_path):
    cfg = replace(cfg, llamacpp_url="http://127.0.0.1:8092")
    _, env = agent_command(make(db, backend_choice="opencode", model_choice="llamacpp/qwen4"),
                           "opencode", cfg, tmp_path, llamacpp_ctx=lambda: 32768)
    conf = json.loads(env["OPENCODE_CONFIG_CONTENT"])
    assert conf["permission"] == {"question": "deny"}
    provider = conf["provider"]["llamacpp"]
    assert provider["npm"] == "@ai-sdk/openai-compatible"
    assert provider["options"]["baseURL"] == "http://127.0.0.1:8092/v1"
    assert provider["models"]["qwen4"]["limit"] == {"context": 32768, "output": 4096}
    assert env["OPENCODE_DISABLE_CLAUDE_CODE_SKILLS"] == "1"


def test_opencode_llamacpp_is_refused_without_a_server(cfg, db, tmp_path):
    with pytest.raises(RunRefused, match=r"\[llamacpp\] url"):
        agent_command(make(db, backend_choice="opencode", model_choice="llamacpp/qwen4"), "opencode", cfg, tmp_path)


def test_the_window_declared_for_a_local_opencode_model_is_read_back():
    config = {"permission": {"question": "deny"},
              "provider": {"llamacpp": {"models": {"qwen4": {"limit": {"context": 32768, "output": 4096}}}}}}
    assert declared_window({"OPENCODE_CONFIG_CONTENT": json.dumps(config)}) == 32768
    assert declared_window({"OPENCODE_CONFIG_CONTENT": json.dumps({"permission": {}})}) is None
    assert declared_window({}) is None and declared_window({"OPENCODE_CONFIG_CONTENT": "not json"}) is None
