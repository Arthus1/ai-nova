import pytest
from dataclasses import replace
from pathlib import Path

from nova.config import Config
from nova.preflight import Check, external_urls, honest_list, kitchen_checks, latency_checks, render, summary


def test_external_urls_finds_what_a_browser_would_load(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(
        '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter">'
        '<script src="/assets/app.js"></script><svg xmlns="http://www.w3.org/2000/svg"></svg>')
    (dist / "assets" / "app.css").write_text(
        "@font-face{src:url(https://fonts.gstatic.com/s/x.woff2)} a{background:url(/assets/a.png)}")
    (dist / "assets" / "app.js").write_text(
        'const a="https://cdn.example.com/x.js";const ns="http://www.w3.org/1999/xhtml";'
        'const help="https://react.dev/errors/418";const local="http://127.0.0.1:4700/api";'
        'import("https://unpkg.com/three")')
    assert external_urls(dist) == [
        "https://cdn.example.com/x.js",
        "https://fonts.googleapis.com/css2?family=Inter",
        "https://fonts.gstatic.com/s/x.woff2",
        "https://unpkg.com/three",
    ]


def test_external_urls_clean_build(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text('<script type="module" src="/assets/index.js"></script>')
    assert external_urls(dist) == []
    assert external_urls(tmp_path / "missing") == []


def test_summary_and_exit_code():
    ok = [Check("a", "pass", ""), Check("b", "warn", "slow")]
    assert summary(ok) == ("1 pass · 1 warn · 0 fail", 0)
    bad = ok + [Check("c", "fail", "dead")]
    assert summary(bad) == ("1 pass · 1 warn · 1 fail", 1)
    optional = ok + [Check("d", "off", "not set up")]
    assert summary(optional) == ("1 pass · 1 warn · 0 fail · 1 off", 0)  # off never fails the run
    assert render([Check("d", "off", "no notes folder")]) == "– d: no notes folder"


def test_latency_checks_warn_above_targets_and_fail_above_budget():
    fast = {"first_token_ms": 1800, "total_ms": 7000, "prompt_tokens": 700}
    assert [c.status for c in latency_checks(fast, 2500)] == ["pass", "pass"]
    slow = {"first_token_ms": 6300, "total_ms": 13000, "prompt_tokens": 700}
    checks = latency_checks(slow, 2500)
    assert checks[0].status == "pass" and checks[1].status == "warn"
    assert "6.3 s" in checks[1].detail and "13.0 s" in checks[1].detail
    fat = {"first_token_ms": 1000, "total_ms": 2000, "prompt_tokens": 2501}
    assert latency_checks(fat, 2500)[0].status == "fail"


def test_honest_list_names_what_leaves_the_machine():
    cfg = Config()
    local = honest_list(cfg)
    assert any("api.anthropic.com" in line for line in local)       # Claude brains always need the network
    assert not any("127.0.0.1" in line for line in local)
    remote = honest_list(replace(cfg, ollama_url="http://ollama.local:11434"))
    assert any("ollama.local" in line and "brain.chat" in line for line in remote)
    assert not any("127.0.0.1" in line for line in honest_list(replace(cfg, llamacpp_url="http://127.0.0.1:8092")))
    served = honest_list(replace(cfg, llamacpp_url="http://gpu-box:8092"))
    assert any("gpu-box" in line and "brain.chat" in line for line in served)


def test_runner_heartbeat_check():
    from nova.preflight import runner_check

    assert runner_check({"age_s": 3.0, "slots_in_use": 1, "info": {"max_parallel": 2}}).status == "pass"
    stale = runner_check({"age_s": 30.0, "slots_in_use": 0, "info": {}})
    assert stale.status == "fail" and "uv run nova runner" in stale.detail
    missing = runner_check(None)
    assert missing.status == "fail" and "uv run nova runner" in missing.detail


def test_quota_errors_are_warnings():
    from nova.preflight import run_result_check

    ok = run_result_check({"status": "finished", "output": "Ready.", "session_id": "s", "cost_usd": 0.0,
                           "backend": "opencode", "id": "r-1"}, 4.2)
    assert ok.status == "pass" and "opencode" in ok.detail and "4.2 s" in ok.detail
    quota = run_result_check({"status": "error", "error": "Free usage limit reached", "output": "",
                              "session_id": None, "cost_usd": None, "backend": "opencode", "id": "r-2"}, 3.0)
    assert quota.status == "warn"
    broken = run_result_check({"status": "error", "error": "Could not start /x", "output": "",
                               "session_id": None, "cost_usd": None, "backend": "claude", "id": "r-3"}, 1.0)
    assert broken.status == "fail"
    wrong = run_result_check({"status": "finished", "output": "Sure!", "session_id": "s", "cost_usd": 0.1,
                              "backend": "claude", "id": "r-4"}, 1.0)
    assert wrong.status == "fail"


def test_memory_checks():
    from nova.preflight import memory_checks

    assert [c.status for c in memory_checks({"nova_without_token": 401, "round_trip": True})] == ["pass"] * 2
    assert [c.status for c in memory_checks({"nova_without_token": 200, "round_trip": False})] == ["fail"] * 2


def test_home_checks():
    from nova.preflight import home_checks
    info = {"status": {"configured": True, "connected": True, "version": "2026.10.4"}, "unavailable": [],
            "probe": '{"entity_id": "sun.sun"}'}
    assert [c.status for c in home_checks(info)] == ["pass"] * 2
    assert home_checks({**info, "probe": "Home Assistant unavailable"})[1].status == "fail"
    assert [c.status for c in home_checks({"status": {"configured": False}})] == ["warn"]
    assert [c.status for c in home_checks({"status": {"configured": True, "connected": False}})] == ["fail"]


def test_known_questions_name_the_notes_a_search_misses():
    from nova.index import Hit
    from nova.preflight import known_question_checks

    def search(question):
        return [Hit("note:AI Brain/Repos/nova.md", "note", "nova", "", 9.0)]

    assert known_question_checks((), search) == []
    good = known_question_checks((("what is nova?", ("AI Brain/Repos/nova.md",)),), search)
    assert [(c.status, c.detail) for c in good] == [("pass", "1 of 1 questions find their notes")]
    bad = known_question_checks((
        ("what is nova?", ("AI Brain/Repos/nova.md",)),
        ("nova vs homeAssistant?", ("AI Brain/Repos/nova.md", "AI Brain/Repos/home-assistant-client.md")),
    ), search)
    assert bad[0].status == "fail"
    assert bad[0].detail == '"nova vs homeAssistant?" misses AI Brain/Repos/home-assistant-client.md'


def test_jev_check():
    from nova.jev import LaneDecision
    from nova.preflight import jev_check
    assert jev_check("off", True, None).status == "pass" and "off" in jev_check("off", True, None).detail
    assert jev_check("on", False, None).status == "warn"
    assert jev_check("on", True, LaneDecision("small", 0.93, None, None)).status == "pass"
    wrong = jev_check("on", True, LaneDecision("high", 0.8, "sonnet", None))
    assert wrong.status == "fail" and "high" in wrong.detail
    assert jev_check("on", True, None).status == "warn"  # no answer: runs go on without Jev


def test_remote_check():
    from nova.preflight import remote_check
    assert remote_check(False, False, None, None) is None  # off: no check
    assert remote_check(True, False, None, None).status == "warn"
    assert remote_check(True, True, 401, None).status == "pass"
    open_door = remote_check(True, True, 200, None)
    assert open_door.status == "fail" and "without signing in" in open_door.detail
    assert remote_check(True, True, None, "ConnectError").status == "fail"


def test_kitchen_checks_pass():
    checks = kitchen_checks(True, 200, 400, "logged_in")
    assert [c.status for c in checks] == ["pass", "pass", "pass"]


def test_kitchen_checks_off_is_off():
    checks = kitchen_checks(False, None, None, "never")
    assert [c.status for c in checks] == ["off", "off"]
    assert "module not installed (uv run nova module add kitchen)" in checks[0].detail


def test_kitchen_session_never_is_warn_not_fail():
    for state in ("never", "expired"):
        session = kitchen_checks(True, 200, 400, state)[-1]
        assert session.status == "warn" and "nova kitchen login" in session.detail
    assert [c.status for c in kitchen_checks(True, 502, 200, "unknown")[:2]] == ["fail", "fail"]


def test_kitchen_session_unknown_is_warn():
    session = kitchen_checks(True, 200, 400, "unknown")[-1]
    assert session.status == "warn" and "unknown" in session.detail


async def test_kitchen_probe_unreadable_or_non_dict_session_is_unknown(tmp_path):
    import httpx
    from nova.preflight import _kitchen_probe
    for body in ([1, 2], "not json", None):
        def handler(request, body=body):
            if request.url.path.endswith("/session"):
                return httpx.Response(200, json=body) if body != "not json" else httpx.Response(200, text=body)
            return httpx.Response(200 if request.url.path.endswith("/filters") else 400)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            checks = await _kitchen_probe(client, "http://nova", replace(Config(data_dir=tmp_path), kitchen_enabled=True))
        assert checks[-1].status == "warn" and "unknown" in checks[-1].detail


def test_the_jev_sort_is_the_one_connection_a_local_turn_may_open():
    from nova.preflight import stayed_local_check
    loop = {"host": "127.0.0.1", "reason": "brain.chat", "loopback": True}
    sort = {"host": "api.typesafe.ai", "reason": "jev.command", "loopback": False}
    cloud = {"host": "api.anthropic.com", "reason": "brain.claude", "loopback": False}
    assert stayed_local_check([loop], "on").detail == "every connection was loopback"
    asked = stayed_local_check([loop, sort], "on")
    assert asked.status == "pass" and "api.typesafe.ai" in asked.detail and "sort" in asked.detail
    assert stayed_local_check([loop, sort], "off").status == "fail"  # Jev is off, so nothing may leave
    assert stayed_local_check([loop, sort, cloud], "on").status == "fail"
    assert "api.anthropic.com" in stayed_local_check([loop, sort, cloud], "on").detail


def test_the_terminal_check():
    from nova.preflight import terminal_check
    from nova.terminals import HERDR_DOWN, HerdrError
    assert terminal_check(None, None).status == "warn" and "not installed" in terminal_check(None, None).detail
    assert terminal_check("/x/herdr", HerdrError(HERDR_DOWN, code="server_not_running")).status == "pass"  # not running is fine
    assert "3 panes" in terminal_check("/x/herdr", 3).detail and terminal_check("/x/herdr", 3).status == "pass"
    assert terminal_check("/x/herdr", HerdrError("herdr did not answer.", code="timeout")).status == "fail"
    assert terminal_check("/x/herdr", 3).name == "NOVA can reach the terminals"
    assert terminal_check("/x/herdr", 3, 2).detail.endswith("gave 3 panes, 2 agents") and terminal_check("/x/herdr", 3, 1).status == "pass"
    unreadable = terminal_check("/x/herdr", 3, HerdrError("I could not read herdr's answer.", code="unreadable"))
    assert unreadable.status == "fail" and "agent list" in unreadable.detail


def test_index_check():
    from nova.preflight import index_check

    none = {"note": 0, "fact": 0, "skill": 0}
    empty = {"notes": 0, "facts": 0, "skills": 0, "vault_notes": 0}
    off = index_check(none, empty, 0, None)
    assert off.status == "off" and "[vault] dir" in off.detail
    here = Path(__file__).parent  # a folder that exists
    empty_dir = index_check(none, empty, 0, here)
    assert empty_dir.status == "warn" and "empty" in empty_dir.detail and "[vault] dir" not in empty_dir.detail
    gone = index_check(none, empty, 0, here / "nope")
    assert gone.status == "warn" and "missing" in gone.detail
    some = {"note": 1, "fact": 0, "skill": 0}
    assert index_check(some, {**empty, "notes": 1}, 0, here).status == "pass"
    facts = {"note": 0, "fact": 2, "skill": 0}
    assert index_check(facts, {**empty, "facts": 2}, 0, None).status == "pass"
    assert index_check(none, {**empty, "facts": 2}, 0, None).status == "fail"  # behind the sources


def test_brain_check_fails_only_without_a_brain_and_says_how_to_get_one():
    from nova.preflight import brain_check

    down = brain_check({"reachable": False, "present": False, "provider": "ollama", "model": "m"})
    assert down.status == "fail" and "install Ollama" in down.detail and "[brain] boot" in down.detail
    assert brain_check({"reachable": True, "present": False, "provider": "ollama", "model": "m"}).status == "fail"
    llama = {"reachable": False, "present": False, "provider": "llamacpp", "model": "qwen4"}
    assert "llama.cpp server is not answering" in brain_check(llama).detail
    assert "does not serve qwen4" in brain_check({**llama, "reachable": True}).detail
    up = brain_check({"reachable": True, "present": True, "provider": "ollama", "model": "m",
                      "live": "ollama:m", "where": "this machine"})
    assert up.status == "pass" and "ollama:m" in up.detail


def test_skills_listed_is_off_without_a_skills_folder():
    from nova.preflight import skill_checks

    probe = "Security scan blocked this skill"
    gone = skill_checks({"listed": 0, "folder": False, "probe": probe})[0]
    assert gone.status == "off" and ".claude/skills" in gone.detail
    assert skill_checks({"listed": 0, "folder": True, "probe": probe})[0].status == "fail"
    assert skill_checks({"listed": 3, "folder": True, "probe": probe})[0].status == "pass"


def test_runs_are_off_without_an_agent_cli(tmp_path, monkeypatch):
    from nova.preflight import has_agent_cli, no_agent_checks

    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    cfg = replace(Config(data_dir=tmp_path), claude_bin="claude", runs_opencode_bin=str(tmp_path / "nope"))
    assert not has_agent_cli(cfg)
    checks = no_agent_checks()
    assert [(c.name, c.status) for c in checks] == [("a real run finishes", "off"), ("stop ends a running agent", "off")]
    assert "Claude Code, opencode, Cursor or Codex" in checks[0].detail
    oc = tmp_path / "opencode"
    oc.write_text("#!/bin/sh\n")
    oc.chmod(0o755)
    assert has_agent_cli(replace(cfg, runs_opencode_bin=str(oc)))
    cl = tmp_path / "claude"
    cl.write_text("#!/bin/sh\n")
    cl.chmod(0o755)
    assert has_agent_cli(replace(cfg, claude_bin=str(cl)))
    # a program named in nova.toml counts as wanted even when missing: the run checks run (and fail)
    assert has_agent_cli(replace(cfg, claude_bin=str(tmp_path / "gone-claude")))
    assert has_agent_cli(replace(cfg, runs_opencode_explicit=True))
    # Cursor and Codex count too
    assert has_agent_cli(replace(cfg, cursor_explicit=True))
    assert has_agent_cli(replace(cfg, codex_explicit=True))
    for name in ("cursor-agent", "codex"):
        found = tmp_path / "bin" / name
        found.parent.mkdir(exist_ok=True)
        found.write_text("#!/bin/sh\n")
        found.chmod(0o755)
        assert has_agent_cli(replace(cfg, **{f"{name.split('-')[0]}_bin": str(found)}))


def test_the_turn_does_not_count_calls_nova_made_on_its_own():
    from nova.preflight import stayed_local_check

    loop = {"host": "127.0.0.1", "reason": "brain.chat", "loopback": True}
    tuya = {"host": "openapi.tuyaeu.com", "reason": "home.tuya", "loopback": False}
    assert stayed_local_check([loop, tuya], "off").status == "pass"  # the token refresh is not the turn
    cloud = {"host": "api.anthropic.com", "reason": "brain.claude", "loopback": False}
    failed = stayed_local_check([loop, tuya, cloud], "off")
    assert failed.status == "fail" and "tuya" not in failed.detail


def test_the_review_queue_folder_is_made_at_startup(cfg):
    from nova.api import create_app
    from test_api import ApiShelf
    from test_chat import FakeBrain
    from nova.net import Outbound

    assert not cfg.review_queue_dir.exists()
    create_app(cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound())
    assert cfg.review_queue_dir.is_dir()


@pytest.mark.parametrize("turn,status", [
    ({"answer": "Notes:\nMemory fact\nI live in Springfield.", "sources": [], "error": None}, "fail"),
    ({"answer": "You live in Springfield.", "sources": [], "error": None}, "fail"),
    ({"answer": "I have nothing stored about that yet.", "sources": [], "error": None}, "pass"),
    ({"answer": "", "sources": [], "error": "brain down"}, "off"),
])
def test_a_personal_question_with_no_notes_invents_nothing(turn, status):
    from nova.preflight import invents_nothing
    assert invents_nothing(turn)[0] == status


def test_voice_tools_check():
    from nova.preflight import voice_tools_check

    assert voice_tools_check({"ffmpeg": "/usr/bin/ffmpeg", "pw-record": "/a", "pw-play": "/b"}).status == "pass"
    fedora = lambda tool: "/usr/bin/dnf" if tool == "dnf" else None  # noqa: E731
    gone = voice_tools_check({"pw-record": "/a"}, which=fedora)
    assert gone.status == "warn"
    assert "ffmpeg is not installed (needed for decoding speech" in gone.detail
    assert "pw-play is not installed (needed for spoken answers" in gone.detail
    assert "pw-record" not in gone.detail
    assert gone.detail.endswith("sudo dnf install ffmpeg-free pipewire-utils")


def test_voice_tools_check_names_this_machines_packages():
    from nova.preflight import voice_tools_check

    def only(manager):
        return lambda tool: f"/usr/bin/{tool}" if tool == manager else None

    nothing = {}
    assert voice_tools_check(nothing, which=only("apt-get")).detail.endswith("sudo apt install ffmpeg pipewire-bin")
    # Arch: pw-record and pw-play are in pipewire-audio (seen in a test VM: pipewire alone left them missing)
    assert voice_tools_check(nothing, which=only("pacman")).detail.endswith("sudo pacman -S ffmpeg pipewire-audio")
    assert "with your package manager" in voice_tools_check(nothing, which=lambda tool: None).detail


def test_the_keep_alive_check_reads_proc(tmp_path):
    from nova.preflight import _keep_alive_probe, keep_alive_check

    assert keep_alive_check(True).status == "pass"
    warn = keep_alive_check(False)
    assert warn.status == "warn" and "15 s" in warn.detail and "Startup shortcut" in warn.detail
    for pid, argv in (("101", b"bash\0-l\0"), ("102", b"sleep\0infinity\0"), ("self", b"x")):
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "cmdline").write_bytes(argv)
    assert _keep_alive_probe(tmp_path).status == "pass"
    (tmp_path / "102" / "cmdline").write_bytes(b"sleep\0100\0")
    assert _keep_alive_probe(tmp_path).status == "warn"


async def test_a_502_from_the_voice_endpoints_shows_its_own_message():
    import httpx

    from nova.preflight import _hands_free_probe, _voice_probe

    error = {"error": "FileNotFoundError: [Errno 2] No such file or directory: 'ffmpeg'"}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/voice":
            return httpx.Response(200, json={"state": "ready"})
        if path == "/api/voice/speak":
            return httpx.Response(200, content=b"RIFF")
        if path == "/api/voice/handsfree":
            return httpx.Response(200, json={"state": "listening"})
        return httpx.Response(502, json=error)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        for probe in (_voice_probe, _hands_free_probe):
            found = await probe(client, "http://nova")
            assert "No such file or directory: 'ffmpeg'" in found.detail and "502" not in found.detail
    plain = httpx.Response(502, text="Bad Gateway", request=httpx.Request("POST", "http://nova/x"))
    with pytest.raises(httpx.HTTPStatusError) as raised:
        plain.raise_for_status()
    from nova.preflight import _failure
    assert "502 Bad Gateway" in _failure(raised.value)


def test_a_long_voice_error_is_shown_as_one_short_line():
    import httpx

    from nova.preflight import _failure

    response = httpx.Response(502, json={"error": "OSError: " + "x" * 500 + "\nffmpeg stderr line"},
                              request=httpx.Request("POST", "http://nova/api/voice/hear"))
    detail = _failure(httpx.HTTPStatusError("502", request=response.request, response=response))
    assert "\n" not in detail and len(detail) == 200 and detail.startswith("OSError: ")


def test_hands_free_warns_when_the_microphone_delivers_silence():
    from nova.preflight import hands_free_check

    status = {"state": "listening", "silent": True, "error": "The microphone delivers silence: every sample is the same."}
    check = hands_free_check(status, {"wake": True, "sentence": "what time is it", "heard": "hey nova what time is it"})
    assert check.status == "warn" and "delivers silence" in check.detail


def test_an_empty_voice_error_falls_back_to_the_status_line():
    import httpx

    from nova.preflight import _failure

    response = httpx.Response(502, json={"error": "  \n"}, request=httpx.Request("POST", "http://nova/api/voice/hear"))
    detail = _failure(httpx.HTTPStatusError("502 Bad Gateway", request=response.request, response=response))
    assert detail == "502 Bad Gateway"
